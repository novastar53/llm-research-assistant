"""Exercise independent CLI clients against the live loopback service and real Git."""

import json
from concurrent.futures import ThreadPoolExecutor

from conftest import add_experiment, advance_branch, init_repo, run_git
from test_navigation import ACK, COMMAND, EVENTS, HEADERS, SSE, event, receipt, serve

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
        assert call("context")["view"]["commit"] == old
        assert call("selection")["experiments"] == [{"id": first, "commit": old}]
        assert call("context")["research"]["selected"] == [
            {"id": first, "branch": "experiments/" + first, "commit": old}
        ]
        assert call("context", "--session", b["id"])["research"]["selected"][0]["commit"] == other
        assert call("explorer", "show", first)["commit"] == old
        assert call("explorer", "show", first, "--revision", tip)["commit"] == tip
        assert call("explorer", "show", "19b")["displayed"] is False
        assert call("context")["view"]["commit"] == other
        assert call("context")["research"]["focus"] == first
        assert call("context", "--session", b["id"])["view"]["initiated_by"] == "user"
        assert client.get(CONTEXT + a["id"] + "&repo=other").is_error
        assert main(["--repo", "@other", "explorer", "show", first, "--port", port]) == 1
        assert call("session", "close", a["id"]) == {"closed": True}
        assert main(["context", "--port", port]) == 1
        assert main(["selection", "--port", port]) == 1
        assert len(call("session", "list")) == 2
    assert run_git(repo, "rev-parse", "HEAD").strip() == other
    assert run_git(repo, "status", "--porcelain") == ""


def test_concurrent_agent_views_keep_research_and_pins(repo):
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
        with (
            client.stream("GET", EVENTS + "?session=" + a, headers=SSE) as sa,
            client.stream("GET", EVENTS + "?session=" + b, headers=SSE) as sb,
        ):
            lines = [sa.iter_lines(), sb.iter_lines()]
            assert all(next(stream) == ": connected" for stream in lines)

            def send(session, target):
                return client.post(
                    COMMAND + "?session=" + session,
                    headers=HEADERS,
                    json={"action": "open", "id": target, "path": "README.md"},
                )

            fa, fb = pool.submit(send, a, "two"), pool.submit(send, b, "one")
            ea, eb = map(event, lines)
            assert ea["id"] == "two" and eb["id"] == "one"
            assert client.post(ACK + "?session=" + b, json=receipt(ea)).is_error
            for key, command in [(a, ea), (b, eb)]:
                assert client.post(ACK + "?session=" + key, json=receipt(command)).is_success
            assert fa.result().json()["displayed"] and fb.result().json()["displayed"]
            context = client.get(CONTEXT + a).json()
            assert context["revision"] == 1 and context["following"]
            assert context["research"]["mode"] == "multiple"
            assert context["research"]["focus"] == "one"
            assert context["research"]["pinned_excerpts"][0]["content"] == "#"
            assert context["view"]["id"] == "two" and context["view"]["path"] == "README.md"
            assert client.post(API + "return?session=" + a, json={}).is_success
            assert client.get(CONTEXT + a).json()["view"]["id"] == "one"
            assert client.post(RESEARCH + a, json=research).is_success
            assert client.get(CONTEXT + a).json()["revision"] == 1
            assert client.post(RESEARCH + a, json={"experiments": [], "focus": "two"}).is_error
            assert client.post(RESEARCH + a, json={"experiments": []}).is_success
            assert client.get(CONTEXT + a).json()["revision"] == 2
            assert client.get(CONTEXT + b).json()["view"]["initiated_by"] == "agent"
            assert client.get(CONTEXT + b).json()["revision"] == 1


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
