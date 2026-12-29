"""Exercise real Git, the loopback CLI and the human-operated dashboard."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
import uvicorn
from conftest import add_experiment

from scientist.api import create_app
from scientist.cli import main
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


def test_lightweight_client_with_real_alias_and_no_site_packages(repo, tmp_path, monkeypatch):
    """Neither client command needs the server's Python dependencies at startup."""
    monkeypatch.setenv("HOME", str(tmp_path))
    commit = add_experiment(repo, "base")
    with serve({"lab": repo, "other": repo}) as (client, port):

        def cli(*args):
            return subprocess.run(
                [sys.executable, "-S", "-m", "scientist.cli", *args, "--port", port],
                env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
                capture_output=True,
                text=True,
                timeout=10,
            )

        selection = [{"id": "base", "commit": commit}]
        client.post("/api/selection?repo=lab", json={"experiments": selection}).raise_for_status()
        read = cli("selection")
        assert read.returncode == 0, read.stderr
        assert json.loads(read.stdout)["experiments"] == selection
        created = cli("--repo", "@lab", "session", "create", "--experiment", "base")
        assert created.returncode == 0, created.stderr
        context = cli("context", "--session", json.loads(created.stdout)["id"])
        assert json.loads(context.stdout)["research"]["selected"][0]["commit"] == commit

        config = tmp_path / "custom.toml"
        config.write_text(f'[repositories]\nlab = "{repo}"\n')
        key = json.loads(created.stdout)["id"]
        monkeypatch.setenv("SCIENTIST_REPOS", str(config))
        monkeypatch.setenv("SCIENTIST_SESSION", key)
        monkeypatch.setenv("SCIENTIST_OWNER_SESSION", key)
        assert cli("selection").returncode == 0
        config.write_text(f'[repositories]\nlab = "{tmp_path}"\n')
        refused = cli("context")
        assert refused.returncode == 1 and not refused.stdout
        assert "no longer matches @lab" in refused.stderr


def test_package_exports_still_resolve():
    import scientist

    assert set(scientist.__all__) <= set(dir(scientist))
    for name in scientist.__all__:
        assert getattr(scientist, name).__name__ == name
    assert scientist.ResearchRepository is ResearchRepository


def test_no_remote_navigation(repo, capsys):
    add_experiment(repo, "base")
    with pytest.raises(SystemExit) as exc:
        main(["explorer", "show", "base"])
    assert exc.value.code == 2 and "invalid choice" in capsys.readouterr().err
    with serve(repo) as (client, _):
        session = client.post("/api/explorer/sessions", json={"name": "test"}).json()
        for query in ("", "?session=" + session["id"]):
            assert client.get(EVENTS + query, headers=SSE).status_code in {404, 405}
            response = client.post(
                COMMAND + query, headers=HEADERS, json={"action": "show", "id": "base"}
            )
            assert response.status_code in {404, 405}
            assert client.post(ACK + query, json={}).status_code in {404, 405}
            assert client.post("/api/explorer/return" + query, json={}).status_code in {404, 405}
        result = client.get("/api/explorer/context?session=" + session["id"]).json()
        assert "view" not in result and "following" not in result
        assert result["research"]["mode"] == "repository"
