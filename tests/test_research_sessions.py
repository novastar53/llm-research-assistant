"""Exercise independent CLI clients against the live loopback service and real Git."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from conftest import add_experiment, advance_branch, init_repo, run_git
from test_navigation import serve

from scientist import sessions
from scientist.cli import main

API = "/api/explorer/"
CREATE = API + "sessions"
CONTEXT = API + "context?session="
RESEARCH = API + "research?session="


def test_independent_cli_and_wrong_worktree(repo, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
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


def test_boundaries_close_and_deleted_pin(repo, monkeypatch):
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
        assert c.post(CREATE + "/close?session=" + key, json={}).is_success
        assert c.get(CONTEXT + key).is_error
        assert c.get(CREATE).json() == []


def test_invalid_edits_leave_verified_snapshot_intact(repo):
    first = add_experiment(repo, "one")
    second = add_experiment(repo, "two")
    first_pin = {"id": "one", "commit": first}
    second_pin = {"id": "two", "commit": second}
    with serve(repo) as (c, _):
        key = c.post(CREATE, json={"name": "A", "experiment": "one"}).json()["id"]
        original = c.get(RESEARCH + key).json()
        url = RESEARCH + key + "&revision=1"
        bad = {**first_pin, "path": "README.md", "start": 100000, "end": 100001}
        run_git(repo, "checkout", "main")
        run_git(repo, "branch", "-D", "experiments/two")
        for edit in (
            {"experiments": [first_pin, second_pin]},
            {"experiments": [{"id": "one", "commit": second}]},
            {"experiments": [first_pin], "excerpt": bad},
            {"experiments": [first_pin], "pinned_excerpts": [bad]},
        ):
            assert 400 <= c.post(url, json=edit).status_code < 500
            assert c.get(RESEARCH + key).json() == original
        assert c.get(CONTEXT + key).json()["revision"] == 1
        assert c.post(url, json={"experiments": []}).json() == {"revision": 2}


def test_recheck_revision_and_close_after_git_validation(repo, monkeypatch):
    one = add_experiment(repo, "one")
    two = add_experiment(repo, "two")
    slow = {"experiments": [{"id": "one", "commit": one}], "focus": "one"}
    fast = {"experiments": [{"id": "two", "commit": two}], "focus": "two"}
    started, resume = Event(), Event()
    resolve = sessions.Research.resolve

    def delayed(self, repo):
        if self.focus == "one":
            started.set()
            assert resume.wait(10)
        return resolve(self, repo)

    monkeypatch.setattr(sessions.Research, "resolve", delayed)
    with serve(repo) as (c, _), ThreadPoolExecutor(1) as pool:
        for close in (False, True):
            key = c.post(CREATE, json={"name": "A"}).json()["id"]
            url = RESEARCH + key + "&revision=1"
            started.clear()
            resume.clear()
            pending = pool.submit(c.post, url, json=slow)
            try:
                assert started.wait(5)
                if close:
                    assert c.post(CREATE + "/close?session=" + key, json={}).is_success
                else:
                    assert c.post(url, json=fast).json() == {"revision": 2}
            finally:
                resume.set()
            if close:
                assert pending.result().is_client_error
                assert c.get(CONTEXT + key).is_client_error
            else:
                assert pending.result().status_code == 409
                assert c.get(CONTEXT + key).json()["research"]["focus"] == "two"


def test_restore_and_offline_cli(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    config = tmp_path / ".config/scientist/repos.toml"
    config.parent.mkdir(parents=True)
    config.write_text(f'[repositories]\nlab = "{repo}"\n')
    old = add_experiment(repo, "one")
    current = advance_branch(repo, "experiments/one", "README.md", "changed")
    pin = {"id": "one", "commit": old, "path": "README.md", "start": 0, "end": 1}
    research = {
        "experiments": [{"id": "one", "commit": old}],
        "focus": "one",
        "excerpt": pin,
        "pinned_excerpts": [pin, {**pin, "commit": current}],
    }
    with serve({"lab": repo}) as (client, port):
        key = client.post(CREATE + "?repo=lab", json={"name": "Review"}).json()["id"]
        assert client.post(RESEARCH + key + "&revision=1", json=research).json() == {"revision": 2}
        context = client.get(CONTEXT + key).json()
        selection = client.get("/api/selection?session=" + key).json()
        assert context["research"]["excerpt"]["content"] == "#"
        assert context["research"]["pinned_excerpts"][1]["content"] == "c"

    path = sessions.SessionStore().root / key / "context.json"
    assert path.stat().st_mode & 0o077 == 0
    assert path.parent.stat().st_mode & 0o077 == 0
    assert '"content"' not in path.read_text()
    assert "directory" not in context

    def offline(*args):
        return subprocess.run(
            [sys.executable, "-m", "scientist.cli", *args],
            env={**os.environ, "SCIENTIST_SESSION": key, "PYTHONPATH": os.pathsep.join(sys.path)},
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=15,
        )

    assert json.loads(offline("context").stdout) == context
    assert json.loads(offline("selection", "--port", port, "--session", key).stdout) == selection
    with serve({"lab": repo}) as (client, _):
        assert client.get(CREATE).json()[0]["id"] == key
        assert client.get(CONTEXT + key).json() == context
        assert client.get(RESEARCH + key).json()["research"] == research
    run_git(repo, "checkout", "main")
    run_git(repo, "branch", "-D", "experiments/one")
    assert offline("context").returncode == 1
    with serve({"lab": repo}) as (client, _):
        assert client.post(CREATE + "/close?session=" + key, json={}).is_success
    assert not path.exists()
    assert offline("selection").returncode == 1


def test_repository_binding_and_corruption(repo, tmp_path):
    other = init_repo(tmp_path / "other")
    with serve({"lab": repo}) as (client, _):
        key = client.post(CREATE + "?repo=lab", json={"name": "A"}).json()["id"]
    for mapping in ({"lab": other}, {"new": repo}, repo):
        with serve(mapping) as (client, _):
            assert client.get(CREATE).json() == []
            assert client.get(CONTEXT + key).is_client_error
            assert client.post(CREATE + "/close?session=" + key, json={}).is_client_error
    with serve({"lab": repo}) as (client, _):
        assert client.get(CONTEXT + key).is_success
        path = sessions.SessionStore().root / key / "context.json"
        path.write_text("{")
        assert client.get(CONTEXT + key).is_client_error
        assert client.post(CREATE + "?repo=lab", json={"name": "B"}).is_success
        assert [s["name"] for s in client.get(CREATE).json()] == ["B"]


def test_two_servers_and_failed_replace(repo, monkeypatch):
    a, b = [add_experiment(repo, name) for name in ("one", "two")]
    with serve(repo) as (first, _), serve(repo) as (second, _), ThreadPoolExecutor(2) as pool:
        key = first.post(CREATE, json={"name": "Shared"}).json()["id"]
        url = RESEARCH + key + "&revision=1"
        writes = [
            pool.submit(client.post, url, json={"experiments": [{"id": name, "commit": sha}]})
            for client, name, sha in ((first, "one", a), (second, "two", b))
        ]
        assert sorted(w.result().status_code for w in writes) == [200, 409]
        original = second.get(CONTEXT + key).json()
        assert original["revision"] == 2

        def fail(*args):
            raise OSError("disk full")

        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", fail)
            assert first.post(
                RESEARCH + key + "&revision=2", json={"experiments": []}
            ).is_client_error
        assert first.get(CONTEXT + key).json() == original
        assert second.post(CREATE + "/close?session=" + key, json={}).is_success
        assert first.get(CONTEXT + key).is_client_error


def test_cli_rejects_changed_alias_before_returning_evidence(repo, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    other = init_repo(tmp_path / "other")
    cfg = tmp_path / ".config/scientist/repos.toml"
    cfg.parent.mkdir(parents=True)
    custom = tmp_path / "original.toml"
    custom.write_text(f'[repositories]\nlab = "{repo}"\n')
    with serve({"lab": repo}) as (client, port):
        key = client.post(CREATE + "?repo=lab", json={"name": "Review"}).json()["id"]
        monkeypatch.setenv("SCIENTIST_SESSION", key)
        cfg.write_text(f'[repositories]\nlab = "{other}"\n')
        assert main(["session", "attach", key, "--port", port]) == 1
        assert not capsys.readouterr().out
        assert main(["--repos", str(custom), "session", "attach", key, "--port", port]) == 0
        assert json.loads(capsys.readouterr().out)["id"] == key
        for command in ("context", "selection"):
            assert main([command, "--port", port]) == 1
            assert not capsys.readouterr().out
    for value in (f'lab = "{other}"', f'renamed = "{repo}"', None):
        if value is None:
            cfg.unlink()
        else:
            cfg.write_text("[repositories]\n" + value + "\n")
        for command in ("context", "selection"):
            for flags in ([], ["--session", key, "--port", port]):
                assert main([command, *flags]) == 1
                output = capsys.readouterr()
                assert not output.out and "no longer matches @lab" in output.err
            assert main(["--repos", str(custom), command]) == 0
            assert json.loads(capsys.readouterr().out)["id"] == key


def test_session_management_scoping_and_stale_edits(repo, tmp_path):
    other = init_repo(tmp_path / "other-lab")
    sha = add_experiment(repo, "study")
    pin = {"id": "study", "commit": sha, "path": "README.md", "start": 0, "end": 1}
    research = {"experiments": [{"id": "study", "commit": sha}], "pinned_excerpts": [pin]}
    mapping = {"lab": repo, "other": other}
    with serve(mapping) as (client, _):
        item = client.post(
            CREATE + "?repo=lab", json={"name": "Before", "research": research}
        ).json()
        key = item["id"]
        rename = CREATE + "/rename?session=" + key
        close = CREATE + "/close?session=" + key
        stamp = {"expected_update": item["updated_at"]}
        change = {**stamp, "name": "  After  "}
        assert client.post(rename + "&repo=other", json=change).is_client_error
        for name in ("   ", "x" * 81, "bad\nname"):
            assert client.post(rename, json={**stamp, "name": name}).is_client_error
        assert (
            client.post(
                rename, json=change, headers={"Origin": "https://wrong.example"}
            ).status_code
            == 403
        )
        renamed = client.post(rename + "&repo=lab", json=change).json()
        assert renamed["name"] == "After" and renamed["revision"] == item["revision"]
        assert renamed["pin_count"] == renamed["experiment_count"] == 1
        assert client.post(rename, json=change).status_code == 409
        assert client.post(close, json=stamp).status_code == 409
    with serve(mapping) as (client, _):
        assert client.get(CREATE).json() == [renamed]
        assert client.get(RESEARCH + key).json()["research"] == research
        assert client.post(RESEARCH + key + "&revision=1", json={"experiments": []}).is_success
        assert (
            client.post(close, json={"expected_update": renamed["updated_at"]}).status_code == 409
        )
        current = client.get(CREATE).json()[0]
        assert current["name"] == "After"
        assert client.post(close, json={"expected_update": current["updated_at"]}).is_success
        assert client.get(CREATE).json() == []


def test_repository_scope_rejects_replaced_checkout_without_restarting(repo, tmp_path):
    original = add_experiment(repo, "one")
    with serve(repo) as (client, _):
        key = client.post(CREATE, json={"name": "Repo", "scope": "repository"}).json()["id"]
        assert client.get(CONTEXT + key).is_success
        repo.rename(tmp_path / "original")
        init_repo(repo)
        foreign = add_experiment(repo, "foreign")
        for url in (CONTEXT + key, RESEARCH + key, "/api/selection?session=" + key):
            assert client.get(url).is_client_error
        assert client.get(CREATE).json() == []
        assert client.post(
            RESEARCH + key + "&revision=1",
            json={"experiments": [{"id": "foreign", "commit": foreign}]},
        ).is_client_error
        assert client.post(CREATE, json={"name": "New", "scope": "repository"}).is_client_error
        saved = sessions.SessionStore().read(key)
        assert saved.revision == 1 and not saved.research.experiments
        repo.rename(tmp_path / "replacement")
        (tmp_path / "original").rename(repo)
        assert client.post(
            RESEARCH + key + "&revision=1",
            json={"experiments": [{"id": "one", "commit": original}]},
        ).is_success


def test_repository_scope_rechecks_identity_after_evidence_resolution(repo, tmp_path, monkeypatch):
    commit = add_experiment(repo, "one")
    replacement = init_repo(tmp_path / "replacement")
    add_experiment(replacement, "foreign")
    with serve(repo) as (client, _):
        key = client.post(
            CREATE, json={"name": "Repo", "scope": "repository", "experiment": "one"}
        ).json()["id"]
        original_resolve = sessions.Research.resolve

        def replace_after_resolution(self, repository):
            result = original_resolve(self, repository)
            repo.rename(tmp_path / "original")
            replacement.rename(repo)
            return result

        operations = [
            lambda: client.get(CONTEXT + key),
            lambda: client.get("/api/selection?session=" + key),
            lambda: client.get(RESEARCH + key),
            lambda: client.post(RESEARCH + key + "&revision=1", json={"experiments": []}),
            lambda: client.post(CREATE, json={"name": "New", "scope": "repository"}),
        ]
        for operation in operations:
            with monkeypatch.context() as patch:
                patch.setattr(sessions.Research, "resolve", replace_after_resolution)
                assert operation().is_client_error
            repo.rename(replacement)
            (tmp_path / "original").rename(repo)
        assert len(client.get(CREATE).json()) == 1
        saved = sessions.SessionStore().read(key)
        assert saved.revision == 1 and saved.research.experiments[0].commit == commit
