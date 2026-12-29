"""Exercise independent CLI clients against the live loopback service and real Git."""

import json
from concurrent.futures import ThreadPoolExecutor

from conftest import add_experiment, advance_branch, init_repo, run_git
from test_navigation import serve

from scientist import sessions
from scientist.cli import main

API = "/api/explorer/"
CREATE = API + "sessions"
CONTEXT = API + "context?session="
RESEARCH = API + "research?session="


def test_independent_cli_and_wrong_worktree(repo, tmp_path, capsys, monkeypatch):
    first = "01-neuron-ablation"
    old = add_experiment(repo, first)
    tip = advance_branch(repo, "experiments/" + first, "blog.md", "updated")
    other = add_experiment(repo, "19b")
    second = init_repo(tmp_path / "other")
    foreign = add_experiment(second, first)
    monkeypatch.chdir(repo)
    monkeypatch.delenv("SCIENTIST_SESSION", raising=False)

    def cli(*args):
        assert main(list(args)) == 0, capsys.readouterr().err
        return json.loads(capsys.readouterr().out)

    assert cli("context")["research"]["mode"] == "repository"
    assert cli("context", "--experiment", first)["research"]["selected"][0]["commit"] == tip
    with serve({"lab": repo, "other": second}) as (client, port):

        def call(*args):
            return cli(*args, "--port", port)

        a = call("session", "create", "--name", "A", "--experiment", first, "--revision", old)
        b = call("session", "create", "--name", "B", "--experiment", "19b")
        c = call("--repo", "@other", "session", "create", "--experiment", first)
        assert len({item["id"] for item in call("session", "list")}) == 3
        assert call("session", "attach", c["id"])["research"]["selected"][0]["commit"] == foreign
        assert call("context")["id"] is None
        monkeypatch.setenv("SCIENTIST_SESSION", a["id"])
        assert "view" not in call("context")
        assert call("selection")["experiments"] == [{"id": first, "commit": old}]
        assert call("context")["research"]["selected"] == [
            {"id": first, "branch": "experiments/" + first, "commit": old}
        ]
        assert call("context", "--session", b["id"])["research"]["selected"][0]["commit"] == other
        assert client.get(CONTEXT + a["id"] + "&repo=other").is_error
        assert call("session", "close", a["id"]) == {"closed": True}
        assert main(["context", "--port", port]) == 1
        assert main(["selection", "--port", port]) == 1
        assert len(call("session", "list")) == 2
    assert run_git(repo, "rev-parse", "HEAD").strip() == other
    assert run_git(repo, "status", "--porcelain") == ""


def test_concurrent_session_reads_and_stale_dashboard_edits(repo):
    first = add_experiment(repo, "one")
    second = add_experiment(repo, "two")
    pin = {"id": "one", "commit": first, "path": "README.md", "start": 0, "end": 1}
    research = {
        "experiments": [{"id": "one", "commit": first}, {"id": "two", "commit": second}],
        "focus": "one",
        "excerpt": pin,
        "pinned_excerpts": [pin],
    }
    with serve(repo) as (client, _), ThreadPoolExecutor(2) as pool:
        a = client.post(CREATE, json={"name": "A", "research": research}).json()["id"]
        b = client.post(CREATE, json={"name": "B"}).json()["id"]
        assert client.get("/api/selection").is_error
        assert client.get(CONTEXT + b).json()["research"]["mode"] == "repository"
        first_read = pool.submit(client.get, CONTEXT + a)
        second_read = pool.submit(client.get, CONTEXT + b)
        context = first_read.result().json()
        assert context["research"]["mode"] == "multiple"
        assert context["research"]["focus"] == "one"
        assert context["research"]["pinned_excerpts"][0]["content"] == "#"
        assert second_read.result().json()["research"]["mode"] == "repository"
        assert client.post(RESEARCH + a, json=research).is_error
        url = RESEARCH + a + "&revision=1"
        assert client.post(url, json={"experiments": [], "focus": "two"}).is_error
        edited = {**research, "focus": "two", "pinned_excerpts": []}
        assert client.post(url, json=edited).json() == {"revision": 2}
        # A lost response can be retried, but a second tab cannot undo the edit.
        assert client.post(url, json=edited).json() == {"revision": 2}
        assert client.post(url, json=research).status_code == 409
        restored = client.get(RESEARCH + a).json()
        assert restored["research"] == edited
        assert restored["revision"] == 2
        assert client.get(CONTEXT + b).json()["revision"] == 1
        assert client.post(RESEARCH + a + "&revision=2", json={"experiments": []}).is_success
        assert client.get(CONTEXT + a).json()["research"]["mode"] == "repository"


def test_boundaries_expiry_and_deleted_pin(repo, monkeypatch):
    add_experiment(repo, "one")
    with serve(repo) as (c, _):
        assert (
            c.post(
                CREATE, json={"name": "X"}, headers={"Origin": "https://wrong.example"}
            ).status_code
            == 403
        )
        assert c.post(CREATE, json={"directory": "/unknown", "name": "a"}).is_error
        assert c.post(CREATE, json={"name": "X", "experiment": "one", "commit": "HEAD"}).is_error
        key = c.post(CREATE, json={"name": "X", "experiment": "one"}).json()["id"]
        assert c.get(CONTEXT + key + "&session=" + key).is_error
        assert c.get("/api/selection?session=").is_error
        monkeypatch.setattr(sessions, "MAX_SESSIONS", 1)
        assert c.post(CREATE, json={"name": "overflow"}).is_error
        run_git(repo, "checkout", "main")
        run_git(repo, "branch", "-D", "experiments/one")
        assert c.get(CONTEXT + key).is_error
        assert c.get(RESEARCH + key).is_error
        monkeypatch.setattr(sessions, "IDLE_SECONDS", -1)
        assert c.get(CONTEXT + key).is_error
        assert c.get(CREATE).json() == []
