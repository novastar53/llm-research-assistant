"""Exercise real Git, the loopback CLI and the same event stream used by the browser."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
import uvicorn
from conftest import add_experiment, advance_branch, init_repo, run_git
from fastapi.testclient import TestClient

from scientist.api import create_app
from scientist.cli import main
from scientist.errors import ScientistError
from scientist.navigation import Open, Show, validate_target
from scientist.repository import ResearchRepository

COMMAND = "/api/explorer/commands"
ACK = "/api/explorer/ack"
EVENTS = "/api/explorer/events"
HEADERS = {"X-Scientist-Explorer": "1"}
SSE = {"Accept": "text/event-stream"}


@contextmanager
def serve(repos):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(create_app(repos), log_level="error", ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(500):
                if server.started:
                    break
                time.sleep(0.01)
            assert server.started
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=5) as c:
                yield c, str(port)
        finally:
            server.should_exit = True
            thread.join(5)
            assert not thread.is_alive()


def event(lines):
    line = next(line for line in lines if line.startswith("data: "))
    return json.loads(line[6:])


def receipt(data, ok=True):
    return {"request_id": data["request_id"], "ok": ok}


def test_lightweight_client_with_real_alias_and_no_site_packages(repo):
    """Neither client command needs the server's Python dependencies at startup."""
    commit = add_experiment(repo, "base")
    with serve({"lab": repo, "other": repo}) as (client, port), ThreadPoolExecutor(1) as pool:

        def cli(*args):
            return subprocess.run(
                [sys.executable, "-S", "-m", "scientist.cli", *args, "--port", port],
                env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
                capture_output=True,
                text=True,
                timeout=10,
            )

        with client.stream("GET", EVENTS + "?repo=lab", headers=SSE) as stream:
            lines = stream.iter_lines()
            assert next(lines) == ": connected"
            wrong = cli("--repo", "@other", "explorer", "show", "base")
            assert wrong.returncode == 1 and "different repository" in wrong.stderr
            future = pool.submit(cli, "--repo", "@lab", "explorer", "show", "base")
            command = event(lines)
            assert command["commit"] == commit
            assert not future.done()
            selection = [{"id": "base", "commit": commit}]
            client.post(
                "/api/selection?repo=lab", json={"experiments": selection}
            ).raise_for_status()
            client.post(ACK + "?repo=lab", json=receipt(command)).raise_for_status()
            result = future.result(timeout=5)
            assert result.returncode == 0, result.stderr
            assert json.loads(result.stdout)["commit"] == commit
            read = cli("selection")
            assert read.returncode == 0, read.stderr
            assert json.loads(read.stdout)["experiments"] == selection


def test_package_exports_still_resolve():
    import scientist

    assert set(scientist.__all__) <= set(dir(scientist))
    for name in scientist.__all__:
        assert getattr(scientist, name).__name__ == name
    assert scientist.ResearchRepository is ResearchRepository


def test_roundtrip_cli_sse_and_pinned_files(repo, capsys):
    add_experiment(repo, "base")
    historical = advance_branch(repo, "experiments/base", "experiment.md", "a\nb\n")
    tip = advance_branch(repo, "experiments/base", "experiment.md", "new")
    (repo / "experiment.md").write_text("uncommitted")
    before = run_git(repo, "show-ref"), run_git(repo, "status", "--porcelain")
    with serve(repo) as (client, port), ThreadPoolExecutor(1) as pool:
        cli = ["explorer", "--port", port]
        assert main([*cli, "graph"]) == 1
        assert "Follow agent" in capsys.readouterr().err
        with client.stream("GET", EVENTS, headers=SSE) as stream:
            assert stream.status_code == 200
            assert stream.headers["content-type"].startswith("text/event-stream")
            assert stream.headers["cache-control"] == "no-store"
            lines = stream.iter_lines()
            assert next(lines) == ": connected"
            for args in [
                ["show", "base"],
                [
                    "open",
                    "base",
                    "--file",
                    "experiment.md",
                    "--revision",
                    historical,
                    "--line",
                    "2",
                ],
                ["highlight", "base", "--ancestors", "--fit"],
                ["highlight", "base", "--descendants"],
                ["fit"],
                ["fit", "base"],
                ["clear"],
                ["graph"],
            ]:
                future = pool.submit(main, [*cli, *args])
                command = event(lines)
                assert command["action"] == args[0]
                if args[0] == "show":
                    assert command["commit"] == tip
                if args[0] == "open":
                    assert command["commit"] == historical and command["line"] == 2
                    assert command["path"] == "experiment.md"
                    assert "uncommitted" not in str(command)
                if args[0] == "highlight":
                    assert command["ids"] == ["base"]
                    assert command["direction"] == args[2][2:]
                    assert command["fit"] == ("--fit" in args)
                assert not future.done()
                assert client.post(ACK, json=receipt(command)).status_code == 200
                assert future.result(timeout=3) == 0
                assert json.loads(capsys.readouterr().out)["action"] == args[0]
                assert client.post(ACK, json=receipt(command)).status_code == 409
            assert main(["explorer", "show", "missing", "--port", port]) == 1
            assert "unknown experiment" in capsys.readouterr().err
        assert client.get("/api/graph").status_code == 200
        assert main([*cli, "clear"]) == 1
    assert before == (run_git(repo, "show-ref"), run_git(repo, "status", "--porcelain"))


def test_scoped_switch_exclusive_listener_and_failed_ack(repo, tmp_path, capsys):
    other = init_repo(tmp_path / "other")
    add_experiment(other, "second")
    with serve({"lab": repo, "other": other}) as (client, port), ThreadPoolExecutor(1) as pool:
        assert client.get(EVENTS, headers=SSE).status_code == 400
        with client.stream("GET", EVENTS + "?repo=lab", headers=SSE) as first:
            lines = first.iter_lines()
            assert next(lines) == ": connected"
            assert client.get(EVENTS + "?repo=other", headers=SSE).status_code == 409
            assert main(["--repo", "@other", "explorer", "graph", "--port", port]) == 1
            assert main(["explorer", "switch", "missing", "--port", port]) == 1
            future = pool.submit(
                main, ["--repo", "@lab", "explorer", "switch", "@other", "--port", port]
            )
            switch = event(lines)
            assert switch["alias"] == "other"
            assert (
                client.post(COMMAND, json={"action": "graph"}, headers=HEADERS).status_code == 409
            )
            assert client.post(ACK + "?repo=lab", json=receipt(switch)).status_code == 409
        target = EVENTS + "?repo=other&resume=" + switch["request_id"]
        assert client.get(target + "0", headers=SSE).status_code == 409
        with client.stream("GET", target, headers=SSE) as second:
            lines = second.iter_lines()
            assert next(lines) == ": connected"
            assert future.result(timeout=3) == 0
            assert json.loads(capsys.readouterr().out)["alias"] == "other"
            future = pool.submit(main, ["explorer", "show", "second", "--port", port])
            command = event(lines)
            assert client.post(ACK + "?repo=lab", json=receipt(command)).status_code == 409
            assert client.post(ACK + "?repo=other", json=receipt(command, False)).status_code == 200
            assert future.result(timeout=3) == 1


def test_guard_and_closed_command_schema(repo):
    app = create_app(repo)
    with TestClient(app, client=("192.0.2.1", 123)) as remote:
        assert remote.get(EVENTS, headers=SSE).status_code == 403
        assert remote.post(COMMAND, headers=HEADERS, json={"action": "graph"}).status_code == 403
    with TestClient(app, client=("127.0.0.1", 123)) as client:
        for header in (
            {"Host": "wrong.test"},
            {"Origin": "https://other.test"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            assert client.get(EVENTS, headers={**SSE, **header}).status_code == 403
            assert client.post(ACK, headers=header, json={}).status_code == 403
        for header in (
            {},
            {**HEADERS, "Origin": "http://testserver"},
            {**HEADERS, "Sec-Fetch-Site": "same-origin"},
            {**HEADERS, "Host": "evil.test"},
        ):
            assert client.post(COMMAND, headers=header, json={"action": "graph"}).status_code == 403
        assert client.post(COMMAND, headers=HEADERS, content="{}").status_code == 415
        for body in [
            {"action": "shell"},
            {"action": "graph", "url": "https://example.org"},
            {"action": "open", "id": "base", "path": "x", "line": 0},
            {"action": "show", "id": "base", "commit": "HEAD"},
            {"action": "highlight", "direction": "invalid", "ids": ["base"]},
            {"action": "fit", "ids": ["a"] * 257},
            {"action": "switch", "alias": "../other"},
        ]:
            assert client.post(COMMAND, headers=HEADERS, json=body).status_code == 422


def test_navigation_rejects_invalid_or_sensitive_targets(repo):
    foreign = add_experiment(repo, "other")
    add_experiment(repo, "base")
    (repo / "link").symlink_to("experiment.json")
    (repo / ".env").write_text("secret")
    (repo / "empty.txt").touch()
    (repo / "image.png").write_bytes(b"image")
    (repo / "binary").write_bytes(b"\0")
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-qm", "files")
    research = ResearchRepository(repo)
    for path, line in [
        ("link", None),
        (".env", None),
        ("../escape", None),
        ("/absolute", None),
        ("missing", None),
        ("empty.txt", 1),
        ("image.png", 1),
        ("binary", None),
    ]:
        with pytest.raises(ScientistError):
            validate_target(research, Open(action="open", id="base", path=path, line=line))
    with pytest.raises(ScientistError):
        validate_target(research, Show(action="show", id="base", commit=foreign))


def test_timeout_disables_stale_connection_and_does_not_replay(repo, monkeypatch):
    monkeypatch.setattr("scientist.navigation.ACK_TIMEOUT", 0.3)
    with serve(repo) as (client, _), ThreadPoolExecutor(1) as pool:
        with client.stream("GET", EVENTS, headers=SSE) as stream:
            lines = stream.iter_lines()
            assert next(lines) == ": connected"
            future = pool.submit(client.post, COMMAND, json={"action": "clear"}, headers=HEADERS)
            stale = event(lines)
            assert future.result(timeout=3).status_code == 409
            assert client.post(ACK, json=receipt(stale)).status_code == 409
        with client.stream("GET", EVENTS, headers=SSE) as stream:
            lines = stream.iter_lines()
            assert next(lines) == ": connected"
            future = pool.submit(client.post, COMMAND, json={"action": "graph"}, headers=HEADERS)
            fresh = event(lines)
            assert fresh["action"] == "graph"
            assert client.post(ACK, json=receipt(fresh)).status_code == 200
            assert future.result(timeout=3).status_code == 200
