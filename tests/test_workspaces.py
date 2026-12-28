"""Repository scoping and direct navigation through the read-only explorer."""

from pathlib import Path

import pytest
from conftest import add_experiment, advance_branch, init_repo
from fastapi.testclient import TestClient

from scientist.api import create_app
from scientist.cli import _serve_paths, build_parser
from scientist.errors import InvalidArgumentError


def test_server_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    parse = build_parser().parse_args
    assert _serve_paths(parse(["serve"])) == "."
    config = tmp_path / ".config/scientist/repos.toml"
    config.parent.mkdir(parents=True)
    config.write_text('[repositories]\nalpha = "~/alpha"\nbeta = "./beta"')
    assert _serve_paths(parse(["serve"])) == {
        "alpha": tmp_path / "alpha",
        "beta": config.parent / "beta",
    }
    assert _serve_paths(parse(["--repo", ".", "serve"])) == "."
    with pytest.raises(InvalidArgumentError):
        _serve_paths(parse(["--repo", ".", "serve", "--repos", str(config)]))
    for bad in ('[repositories]\n"../x" = "."', "[repositories]", "broken", "[repositories]\nx=3"):
        config.write_text(bad)
        with pytest.raises(InvalidArgumentError):
            _serve_paths(parse(["serve", "--repos", str(config)]))


def test_scoped_explorer(tmp_path: Path) -> None:
    paths = {key: init_repo(tmp_path / key) for key in ("alpha", "beta")}
    heads = {}
    for key, path in paths.items():
        add_experiment(path, "trial", title=key)
        heads[key] = advance_branch(path, "experiments/trial", "result.txt", key)

    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("explorer")
    client = TestClient(create_app(paths, static_dir=dist))
    assert client.get("/api/repositories").json() == ["alpha", "beta"]
    assert client.get("/").url.path == "/repos/alpha"
    assert client.get("/repos/beta/experiments/trial?commit=aaaaaaa").text == "explorer"
    assert client.get("/repos/unknown").status_code == 404
    for key in ("beta", "alpha", "beta"):
        params = {"repo": key}
        assert client.get("/api/graph", params=params).json()["repository"] == key
        base = "/api/experiments/trial"
        assert client.get(base, params=params).json()["manifest"]["title"] == key
        assert client.get(base + "/commits", params=params).json()[0]["commit"] == heads[key]
        assert client.get(base + "/files", params=params).json()["commit"] == heads[key]
        assert (
            client.get(base + "/file", params={**params, "path": "result.txt"}).json()["content"]
            == key
        )
    assert client.get(base + "/files?repo=alpha&commit=" + heads["beta"]).status_code == 400
    for url in (
        "/api/graph?repo=../alpha",
        "/api/graph?repo=alpha&repo=beta",
        "/api/heads?repo=unknown",
        base + "/file/raw?repo=unknown&path=x.png",
    ):
        assert client.get(url).status_code == 404
    single = TestClient(create_app(paths["alpha"], static_dir=dist))
    assert single.get("/api/repositories").json() == []
    assert single.get("/experiments/trial").text == "explorer"
    assert single.get("/api/graph?repo=beta").status_code == 404


def test_explorer_has_no_model_endpoints_or_launch_flags(tmp_path: Path) -> None:
    client = TestClient(create_app(init_repo(tmp_path / "lab"), static_dir=tmp_path / "absent"))
    assert client.get("/api/chat/status").status_code == 404
    assert client.post("/api/chat", json={}).status_code == 404
    parse = build_parser().parse_args
    assert parse(["serve", "--monitor-runs"]).monitor_runs
    for flag in (["--chat"], ["--chat-model", "model"], ["--chat-allow-hosted"]):
        with pytest.raises(SystemExit) as error:
            parse(["serve", *flag])
        assert error.value.code == 2
