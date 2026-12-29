"""Exercise the desktop child using real pipes, Git, Uvicorn and HTTP."""

import json
import os
import select
import socket
import subprocess
import sys
from contextlib import contextmanager
from http.client import HTTPConnection

import pytest
from conftest import add_experiment


@pytest.fixture
def frontend(tmp_path):
    dist = tmp_path / "web interface"
    dist.mkdir()
    (dist / "index.html").write_text("test page")
    return dist


@contextmanager
def child(dist, port, *args):
    with subprocess.Popen(
        [
            sys.executable,
            "-m",
            "scientist.desktop",
            "--frontend",
            str(dist),
            "--port",
            str(port),
            *map(str, args),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as process:
        try:
            assert select.select([process.stdout], [], [], 20)[0], "Startup timed out"
            yield process, os.read(process.stdout.fileno(), 1)
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                raise


def request(port, path):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path)
        result = connection.getresponse()
        return result.status, result.getheader("Location"), result.read()
    finally:
        connection.close()


def test_owned_server_and_immediate_relaunch(repo, frontend, tmp_path):
    add_experiment(repo, "trial")
    config = tmp_path / "my repositories.toml"
    config.write_text("[repositories]\nlab = " + json.dumps(str(repo)) + "\n")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    with child(frontend, port, "--repos", config) as (process, signal):
        assert signal == b"R", process.stderr.read()
        assert request(port, "/")[:2] == (307, "/repos/lab")
        assert request(port, "/repos/lab")[2] == b"test page"
        graph = json.loads(request(port, "/api/graph?repo=lab")[2])
        assert not graph["monitor_runs"]
        assert graph["nodes"][0]["manifest"]["id"] == "trial"
        with child(frontend, port, "--repo", repo) as (second, signal):
            assert not signal
        assert second.returncode == 22
        assert request(port, "/api/repositories")[2] == b'["lab"]'
    # Dropping the pipe simulates both app quit and an unexpected parent exit.
    assert process.returncode == 0
    with child(frontend, port, "--repo", repo, "--monitor-runs") as (process, signal):
        assert signal == b"R", process.stderr.read()
        assert request(port, "/")[2] == b"test page"
        assert json.loads(request(port, "/api/graph")[2])["monitor_runs"]
    assert process.returncode == 0


def test_missing_build_or_invalid_config_never_signals_ready(frontend, tmp_path, repo):
    config = tmp_path / "repos.toml"
    config.write_text("[repositories]\n")
    for dist, flag, path, expected in [
        (tmp_path / "missing", "--repo", repo, 20),
        (frontend, "--repo", tmp_path / "invalid", 21),
        (frontend, "--repos", config, 21),
    ]:
        with child(dist, 0, flag, path) as (process, signal):
            assert not signal
        assert process.returncode == expected


def test_watch_requires_opt_in_and_uses_private_pipe(frontend, repo, tmp_path, monkeypatch):
    monkeypatch.setenv("SCIENTIST_REX", str(tmp_path / "missing"))
    with child(frontend, 0, "--repo", repo, "--watch-runs") as (process, signal):
        assert not signal
    assert process.returncode == 2
    with child(frontend, 0, "--repo", repo, "--monitor-runs") as (process, signal):
        assert signal == b"R"
        assert not select.select([process.stdout], [], [], 0.25)[0]
    with child(frontend, 0, "--repo", repo, "--monitor-runs", "--watch-runs") as (process, signal):
        assert signal == b"R"
        assert select.select([process.stdout], [], [], 5)[0]
        packet = json.loads(process.stdout.readline())
        assert packet["unavailable"] and not packet["finished"]
        assert str(tmp_path) not in json.dumps(packet)
    assert process.returncode == 0


def test_private_repository_map_is_pinned_to_server(frontend, repo, tmp_path):
    config = tmp_path / "repos.toml"
    config.write_text(f"[repositories]\nlab = {json.dumps(os.path.relpath(repo, tmp_path))}\n")
    with child(frontend, 0, "--repos", config, "--send-repositories") as (process, signal):
        assert signal == b"R"
        config.write_text('[repositories]\nlab = "/changed"\n')
        assert select.select([process.stdout], [], [], 5)[0]
        assert json.loads(process.stdout.readline()) == {"lab": str(repo.resolve())}
    with child(frontend, 0, "--repo", repo, "--send-repositories") as (process, signal):
        assert signal == b"R"
        assert select.select([process.stdout], [], [], 5)[0]
        assert json.loads(process.stdout.readline()) == {"": str(repo.resolve())}
