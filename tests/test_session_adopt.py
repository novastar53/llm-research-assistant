"""Run independent CLI stand-ins across multiple shell calls, without model access."""

import json
import os
import select
import shlex
import shutil
import subprocess
import sys
import time
from contextlib import ExitStack

import pytest
from conftest import add_experiment, run_git
from test_navigation import serve
from test_research_sessions import CREATE
from test_session_owner import state

from scientist.session_owner import ownership
from scientist.session_store import SessionStore


@pytest.fixture
def agents(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("SCIENTIST_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path.resolve() / "state with spaces"))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(sys.path))
    for name in ("codex", "claude"):
        shutil.copy("/bin/bash", tmp_path / name)
    with ExitStack() as stack:

        def start(folder, name="codex", *args):
            # A real long-lived parent. Each CLI gets a fresh environment.
            process = subprocess.Popen(
                [tmp_path / name, "--norc", "--noprofile", "-s", "--", *args],
                cwd=folder,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )

            def stop():
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)

            stack.callback(stop)

            def run(*argv, error=None, cwd=folder):
                cmd = shlex.join([sys.executable, "-m", "scientist.cli", *argv])
                # Bash 3.2 can retain a subshell with the same executable
                # name as the fake agent. Replace it explicitly so only the
                # persistent test process represents Codex or Claude.
                process.stdin.write(f"(cd {shlex.quote(str(cwd))} && exec {cmd}); echo status=$?\n")
                process.stdin.flush()
                assert select.select([process.stdout], [], [], 20)[0]
                output = ""
                while True:
                    line = process.stdout.readline()
                    assert line, output
                    if line.startswith("status="):
                        break
                    output += line
                if error:
                    assert line == "status=1\n" and error in output, output
                    return
                assert line == "status=0\n", output
                if "adopt" in argv:
                    markers = list(SessionStore().root.glob(".adopt-*"))
                    assert any(m.name.startswith(f".adopt-{process.pid}-") for m in markers), (
                        process.pid,
                        markers,
                    )
                return json.loads(output)

            run.stop = stop
            return run

        yield start


def linked(repo, name):
    add_experiment(repo, name)
    run_git(repo, "checkout", "main")
    path = repo.resolve().parent / ("tree " + name)
    run_git(repo, "worktree", "add", str(path), "experiments/" + name)
    return path


def detached(key):
    store = SessionStore()
    for _ in range(200):
        with store.locked():
            if ownership(store, store.read(key))["state"] == "detached":
                return
        time.sleep(0.01)
    pytest.fail("lock still held after agent exit")


def test_live_agent_preserves_files_and_resolves_context(repo, tmp_path, agents):
    tree = linked(repo, "one")
    other = linked(repo, "two")
    config = tmp_path / "custom.toml"
    config.write_text(f'[repositories]\nlab = "{repo}"\n')
    pin = run_git(tree, "rev-parse", "HEAD").strip()
    (tree / "README.md").write_text("staged")
    run_git(tree, "add", "README.md")
    (tree / "README.md").write_text("pending")
    (tree / ".gitignore").write_text("data\n")
    (tree / "data").write_text("ignored")
    (tree / "notes").mkdir()
    (tree / "notes/file").write_text("untracked")

    def snapshot():
        return [
            run_git(tree, *args)
            for args in [
                ("status", "--porcelain", "--ignored"),
                ("diff",),
                ("diff", "--cached"),
                ("worktree", "list", "--porcelain"),
            ]
        ]

    before = snapshot()
    codex = agents(tree / "notes")
    call = ("--repos", str(config), "session", "adopt")
    result = codex(*call, "--name", "One", "--experiment", "one")
    key = result["id"]
    assert result["created"] and result["alias"] == "lab"
    assert result["workspace"]["dirty"] and result["workspace"]["path"] == str(tree)
    assert result["workspace"]["storage"] == "existing"
    assert snapshot() == before
    assert (tree / "data").read_text() == "ignored"
    assert (tree / "notes/file").read_text() == "untracked"
    assert codex("context")["research"]["selected"] == [
        {"id": "one", "commit": pin, "branch": "experiments/one"}
    ]
    assert codex("workspace", "inspect")["session_id"] == key
    assert codex("selection")["id"] == key
    assert not codex("session", "adopt")["created"]
    codex("context", "--session", "a" * 32, error="different research session")
    codex(*call, cwd=other, error="already attached")
    codex("session", "attach", key, "--agent", "codex", error="attached", cwd=repo)
    expected = {"state": "attached", "agent": "codex"}
    with serve({"lab": repo}) as (c, _):
        assert state(c, key) == expected
        assert c.post(CREATE + "/close?session=" + key, json={}).status_code == 409
    claude = agents(tree, "claude")
    assert claude("context")["id"] is None
    claude(*call, error="attached")
    with serve({"lab": repo}) as (c, _):
        assert state(c, key) == expected
        codex.stop()
        detached(key)
        assert claude(*call)["id"] == key
        assert state(c, key) == {"state": "attached", "agent": "claude"}
        claude.stop()
        detached(key)
        assert c.post(CREATE + "/close?session=" + key, json={}).is_success
    assert snapshot() == before
    assert not list(SessionStore().root.glob(".adopt-*"))


def test_reject_wrong_checkout_and_server(repo, agents):
    tree = linked(repo, "one")
    run = agents(tree)
    run("session", "adopt", cwd=repo, error="linked experiment")
    run("session", "adopt", "--experiment", "two", error="different experiment")
    agents(tree, "codex", "app-server")("session", "adopt", error="inside a local")
    run_git(repo, "worktree", "lock", str(tree))
    run("session", "adopt", error="locked")
    run_git(repo, "worktree", "unlock", str(tree))
    run_git(tree, "checkout", "--detach")
    run("session", "adopt", error="not an experiment")
    assert not SessionStore().list(strict=True)


def test_explicit_session_and_new_managed_child(repo, agents):
    tree = linked(repo, "one")
    with serve(repo) as (client, _):
        key = client.post(CREATE, json={"name": "Saved", "experiment": "one"}).json()["id"]
    run = agents(tree)
    assert run("session", "adopt", "--session", key)["name"] == "Saved"
    child = run("extend", "one", "two", "--title", "Child", "--workspace")
    assert run("context")["id"] == key
    child_agent = agents(child["workspace"]["path"])
    adopted = child_agent("session", "adopt")
    assert adopted["id"] == child["session_id"]
    assert adopted["workspace"]["storage"] == "session"
    assert child_agent("context")["research"]["focus"] == "two"
    child_agent.stop()
    detached(adopted["id"])
    run.stop()
    detached(key)


def test_watcher_failure_rolls_back_only_new_records(repo, agents, monkeypatch, capsys):
    from scientist import adoption_watch, session_adopt
    from scientist.agent_process import Agent
    from scientist.cli import main

    tree = linked(repo, "one")
    monkeypatch.chdir(tree)
    monkeypatch.setattr(session_adopt, "current_agent", lambda: Agent("codex", os.getpid(), "1"))
    monkeypatch.setattr(adoption_watch, "__file__", str(tree / "does-not-exist"))
    store = SessionStore()
    assert main(["session", "adopt"]) == 1
    assert "Cannot monitor" in capsys.readouterr().err
    assert store.list(strict=True) == []
    with serve(repo) as (client, _):
        key = client.post(CREATE, json={"name": "Saved", "experiment": "one"}).json()["id"]
    before = store.read(key)
    assert main(["session", "adopt", "--session", key]) == 1
    assert "Cannot monitor" in capsys.readouterr().err
    assert store.read(key) == before
    assert not list(store.root.glob(".adopt-*"))


def test_racing_agents_get_one_claim(repo, agents):
    from concurrent.futures import ThreadPoolExecutor

    tree = linked(repo, "race")
    first, second = agents(tree), agents(tree)

    def claim(run):
        try:
            return run("session", "adopt")
        except AssertionError as exc:
            assert "An agent is attached" in str(exc)
            return None

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(claim, [first, second]))
    (winner,) = [r for r in results if r]
    assert [item.id for item in SessionStore().list(strict=True)] == [winner["id"]]
    first.stop()
    second.stop()
    detached(winner["id"])


def test_wrong_alias_and_saved_target(repo, agents, tmp_path):
    tree = linked(repo, "one")
    linked(repo, "two")
    config = tmp_path / "lab.toml"
    config.write_text(f'[repositories]\na = "{repo}"\nb = "{repo}"\n')
    with serve({"a": repo}) as (c, _):
        key = c.post(CREATE + "?repo=a", json={"name": "other", "experiment": "two"}).json()["id"]
    run = agents(tree)
    call = ("--repos", str(config))
    run(*call, "session", "adopt", error="Multiple aliases")
    run(*call, "--repo", "@a", "session", "adopt", "--session", key, error="does not match")
    run(*call, "--repo", "@b", "session", "adopt", "--session", key, error="different repository")
    result = run(*call, "--repo", "@a", "session", "adopt")
    assert run("context")["alias"] == "a"
    config.write_text(f'[repositories]\na = "{tree}"\n')
    run("context", error="no longer matches")
    run.stop()
    detached(result["id"])


def test_reuse_preserves_earlier_evidence_and_advanced_tip(repo, agents):
    tree = linked(repo, "one")
    run = agents(tree)
    result = run("session", "adopt")
    run.stop()
    detached(result["id"])
    run_git(tree, "commit", "--allow-empty", "-m", "later")
    again = agents(tree)
    adopted = again("session", "adopt")
    assert adopted["id"] == result["id"]
    assert adopted["workspace"]["commit"] != result["workspace"]["commit"]
    assert again("context")["research"]["selected"][0]["commit"] == result["workspace"]["commit"]
    again.stop()
    detached(result["id"])


def test_checkout_moving_during_inspection_fails_closed(repo, agents, monkeypatch, capsys):
    from scientist import session_adopt
    from scientist.agent_process import Agent
    from scientist.cli import main

    tree = linked(repo, "one")
    monkeypatch.chdir(tree)
    monkeypatch.setattr(session_adopt, "current_agent", lambda: Agent("codex", os.getpid(), "1"))
    inspect = session_adopt._inspect

    def move(*args):
        result = inspect(*args)
        run_git(tree, "commit", "--allow-empty", "-m", "concurrent")
        return result

    monkeypatch.setattr(session_adopt, "_inspect", move)
    assert main(["session", "adopt"]) == 1
    assert "changed during adoption" in capsys.readouterr().err
    assert not SessionStore().list(strict=True)
