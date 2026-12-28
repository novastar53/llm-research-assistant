"""The agent receives verified Git excerpts, never text supplied by a browser."""

import json

import pytest
from conftest import add_experiment, advance_branch, run_git
from fastapi.testclient import TestClient
from test_navigation import serve

from scientist.api import create_app
from scientist.cli import main

URL = "/api/selection"
LOCAL = ("127.0.0.1", 5001)


def snapshot(commit, **overrides):
    target = {"id": "trial", "commit": commit}
    return {
        "experiments": [target],
        "excerpt": {**target, "path": "blog.md", "start": 0, "end": 3, **overrides},
    }


@pytest.fixture
def historical(repo):
    add_experiment(repo, "trial")
    old = advance_branch(repo, "experiments/trial", "blog.md", "é🌎 first\r\nsecond\r\nend")
    advance_branch(repo, "experiments/trial", "blog.md", "new content")
    (repo / "blog.md").write_text("unsaved changes")
    return old


def test_selection_cli_historical_unicode_and_clear(repo, historical, capsys):
    with serve(repo) as (client, port):
        body = snapshot(historical, start=3, end=19)
        assert client.post(URL, json=body).status_code == 200
        assert main(["selection", "--port", port]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["experiments"] == body["experiments"]
        assert result["excerpt"] == {
            **body["excerpt"],
            "type": "text",
            "start_line": 1,
            "end_line": 2,
            "content": " first\r\nsecond\r\n",
        }
        # An older client can replace an excerpt without changing its graph selection.
        assert client.post(URL, json={"experiments": body["experiments"]}).status_code == 200
        result = client.get(URL).json()
        assert "excerpt" not in result
        assert result["experiments"] == body["experiments"]


def test_selection_is_scoped_to_local_repo_and_rechecked(repo, historical):
    app = create_app({"lab": repo, "other": repo})
    url = URL + "?repo=lab"
    with TestClient(app, client=LOCAL) as client:
        body = snapshot(historical)
        assert client.post(url, json=body).status_code == 200
        assert client.get(URL).json()["excerpt"]["content"] == "é🌎"
        assert client.get(URL + "?repo=other").status_code == 400
        with TestClient(app, client=("192.0.2.1", 5010)) as remote:
            assert remote.get(URL).status_code == 400
            assert remote.post(url, json=body).status_code == 400
        run_git(repo, "checkout", "-f", "main")
        run_git(repo, "branch", "-D", "experiments/trial")
        assert client.get(URL).status_code == 404


def test_selection_rejects_untrusted_coordinates_and_content(repo, historical):
    with TestClient(create_app(repo), client=LOCAL) as client:
        for bad in [
            {"content": "forged"},
            {"start_line": 99},
            {"path": ".env.local"},
            {"path": "dir/id_rsa"},
            {"path": "a\x00b"},
            {"start": True},
            {"start": -1},
            {"end": 0},
            {"end": 16_385},
            {"start": 3, "end": 3},
            {"start": 9, "end": 3},
        ]:
            assert client.post(URL, json=snapshot(historical, **bad)).status_code in {400, 422}
        for mismatch in [{"id": "other"}, {"commit": "c" * 40}]:
            body = snapshot(historical)
            body["excerpt"].update(mismatch)
            assert client.post(URL, json=body).status_code == 400
        assert client.get(URL).status_code == 400


def test_selection_never_truncates_or_reads_worktree_paths(repo, historical):
    (repo / "link").symlink_to("blog.md")
    (repo / "binary").write_bytes(b"a\0b")
    run_git(repo, "add", "link", "binary")
    run_git(repo, "commit", "-qm", "other file kinds")
    head = run_git(repo, "rev-parse", "HEAD").strip()
    with TestClient(create_app(repo), client=LOCAL) as client:
        for commit, bad in [
            (historical, {"end": 2}),
            (historical, {"start": 2}),
            (historical, {"end": 300}),
            (historical, {"path": "../blog.md"}),
            (historical, {"path": "/etc/hosts"}),
            (historical, {"path": "missing.txt"}),
            (head, {"path": "link"}),
            (head, {"path": "binary"}),
        ]:
            assert client.post(URL, json=snapshot(commit, **bad)).status_code == 200
            response = client.get(URL)
            assert 400 <= response.status_code < 500
            assert "excerpt" not in response.json()
