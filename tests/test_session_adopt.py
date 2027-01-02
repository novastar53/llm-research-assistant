"""Run independent CLI stand-ins across multiple shell calls, without model access."""

import argparse
import json
import os
import select
import shlex
import shutil
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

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
        if key.startswith("SCIENTIST_") or key in {"CODEX_THREAD_ID", "CODEX_SESSION_ID"}:
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path.resolve() / "state with spaces"))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(sys.path))
    for name in ("codex", "claude", "codex-exec-server"):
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

            def run(*argv, error=None, cwd=folder, thread=None, session=None, executor=False):
                labels = []
                if thread is not None:
                    labels = [
                        "env",
                        f"CODEX_THREAD_ID={thread}",
                        f"CODEX_SESSION_ID={session or thread}",
                    ]
                cmd = shlex.join([*labels, sys.executable, "-m", "scientist.cli", *argv])
                if executor:
                    cmd = shlex.join([str(tmp_path / "codex-exec-server"), "-c", cmd + "; exit $?"])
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
                if "adopt" in argv and thread is None:
                    markers = list(SessionStore().root.glob(".adopt-*"))
                    assert any(m.name.startswith(f".adopt-{process.pid}-") for m in markers), (
                        process.pid,
                        markers,
                    )
                return json.loads(output)

            run.pid = process.pid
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


def test_watcher_loss_reserves_session_until_agent_exits(repo, agents, monkeypatch, capsys):
    from scientist import adoption_watch, agent_process, session_adopt
    from scientist.cli import main

    tree = linked(repo, "one")
    other = linked(repo, "two")
    codex = agents(tree)
    claude = agents(tree, "claude")
    watcher = []
    real_popen = subprocess.Popen

    def capture_watcher(command, *args, **kwargs):
        child = real_popen(command, *args, **kwargs)
        if adoption_watch.__file__ in command:
            watcher.append(child)
        return child

    # Capture only our own child so we can stop the real watcher on both OSes.
    with monkeypatch.context() as patch:
        patch.chdir(tree)
        patch.setattr(agent_process.os, "getppid", lambda: codex.pid)
        patch.setattr(session_adopt.subprocess, "Popen", capture_watcher)
        assert main(["session", "adopt"]) == 0
        key = json.loads(capsys.readouterr().out)["id"]
    (helper,) = watcher
    helper.kill()
    helper.wait(timeout=5)
    with serve(repo) as (client, _):
        assert state(client, key) == {"state": "attached", "agent": "codex"}
        assert client.post(CREATE + "/close?session=" + key, json={}).status_code == 409
        claude("session", "adopt", error="attached")
        claude("session", "attach", key, "--agent", "claude", cwd=repo, error="attached")
        codex("session", "adopt", cwd=other, error="already attached")
        assert codex("context")["id"] == key
        assert not codex("session", "adopt")["created"]
        assert codex("workspace", "create", "--experiment", "one")["session_id"] == key
        with monkeypatch.context() as patch:

            def inaccessible(pid):
                raise PermissionError

            patch.setattr(agent_process, "_identity", inaccessible)
            assert state(client, key)["state"] == "unknown"
            assert client.post(CREATE + "/close?session=" + key, json={}).status_code == 409
    codex.stop()
    detached(key)
    assert not list(SessionStore().root.glob(".adopt-*"))
    assert claude("session", "adopt")["id"] == key
    claude.stop()
    detached(key)


def test_recycled_pid_is_not_a_live_owner(agents):
    from scientist.agent_process import Agent, original_agent_alive

    assert not original_agent_alive(Agent("codex", os.getpid(), "stale"))


def test_unmerged_index_without_merge_head(repo, agents):
    tree = linked(repo, "one")
    (tree / "README.md").write_text("stashed\n")
    run_git(tree, "stash", "push")
    (tree / "README.md").write_text("new base\n")
    run_git(tree, "commit", "-am", "new base")
    run_git(tree, "stash", "pop", check=False)
    before = run_git(tree, "ls-files", "--unmerged")
    assert "README.md" in before
    assert not (tree / run_git(tree, "rev-parse", "--git-path", "MERGE_HEAD").strip()).exists()
    (tree / "notes").mkdir()
    run = agents(tree)
    run("session", "adopt", error="unmerged")
    run("session", "adopt", cwd=tree / "notes", error="unmerged")
    assert run_git(tree, "ls-files", "--unmerged") == before
    assert not SessionStore().list(strict=True)


@pytest.mark.parametrize("during_inspection", [False, True])
def test_stale_managed_registration_blocks_claim(
    repo, agents, monkeypatch, capsys, during_inspection
):
    from scientist import session_adopt
    from scientist.agent_process import Agent
    from scientist.cli import main

    tree = linked(repo, "one")
    with serve(repo) as (client, _):
        key = client.post(CREATE, json={"name": "pending", "experiment": "one"}).json()["id"]
    store = SessionStore()
    saved = store.read(key)
    managed = store.root.parent / "workspaces" / key
    managed.parent.mkdir()

    def leave_registration():
        run_git(repo, "worktree", "add", "--detach", str(managed), "main")
        managed.rename(tree.parent / "moved")

    if during_inspection:
        inspect = session_adopt._inspect

        def change(*args):
            result = inspect(*args)
            leave_registration()
            return result

        monkeypatch.setattr(session_adopt, "_inspect", change)
    else:
        leave_registration()
    monkeypatch.chdir(tree)
    monkeypatch.setattr(session_adopt, "current_agent", lambda: Agent("codex", os.getpid(), "1"))
    assert main(["session", "adopt", "--session", key]) == 1
    assert "managed workspace" in capsys.readouterr().err
    assert store.read(key) == saved
    assert not list(store.root.glob(".adopt-*"))


def test_versioned_claude_launcher(repo, agents, tmp_path):
    from scientist.agent_process import _versioned_launcher

    tree = linked(repo, "one")
    link = tmp_path / "claude"
    binary = tmp_path / "versions" / "2.1.0"
    binary.parent.mkdir()
    link.rename(binary)
    link.symlink_to(binary)
    assert _versioned_launcher(str(binary), str(tmp_path / "codex")) is None
    run = agents(tree, "claude")
    adopted = run("session", "adopt")
    assert adopted["ownership"]["agent"] == "claude"
    assert run("context")["id"] == adopted["id"]
    run.stop()
    detached(adopted["id"])


ROOT_A = "00000000-0000-7000-8000-000000000001"
ROOT_B = "00000000-0000-7000-8000-000000000002"


def test_desktop_adoption_is_per_conversation(repo, agents):
    tree = linked(repo, "one")
    other = linked(repo, "two")
    (tree / "untracked.txt").write_text("preserve")
    before = run_git(tree, "status", "--porcelain")
    shared = agents(tree, "codex", "app-server")
    first = shared("session", "adopt", thread=ROOT_A)
    key = first["id"]
    assert first["workspace"]["dirty"]
    assert shared("context", thread=ROOT_A)["id"] == key
    assert shared("workspace", "inspect", thread=ROOT_A)["session_id"] == key
    assert not shared("session", "adopt", thread=ROOT_A)["created"]
    assert shared("context", thread=ROOT_B)["id"] is None
    shared("session", "adopt", thread=ROOT_B, error="attached")
    shared("session", "adopt", thread=ROOT_A, cwd=other, error="already attached")
    second = shared("session", "adopt", thread=ROOT_B, cwd=other)
    assert second["id"] != key
    shared("session", "detach", "--session", key, thread=ROOT_B, error="does not own")
    # Subagent labels and malformed IDs cannot seize or detach a root session.
    shared("session", "adopt", thread=ROOT_B, session=ROOT_A, error="inside a local")
    shared("session", "adopt", thread="../bad", error="inside a local")
    shared("session", "detach", thread=ROOT_B, session=ROOT_A, error="owning Codex")
    with serve(repo) as (client, _):
        assert state(client, key) == {"state": "attached", "agent": "codex"}
        assert client.post(CREATE + "/close?session=" + key, json={}).status_code == 409
    cli = agents(tree, "claude")
    cli("session", "adopt", error="attached")
    # Owner persists after a shared server exits/restarts. No time-based takeover.
    shared.stop()
    restarted = agents(tree, "codex", "app-server")
    assert restarted("context", thread=ROOT_A)["id"] == key
    assert restarted("session", "detach", thread=ROOT_A)["ownership"]["state"] == "detached"
    assert restarted("context", thread=ROOT_A)["id"] is None
    assert restarted("context", thread=ROOT_B, cwd=other)["id"] == second["id"]
    assert cli("session", "adopt")["id"] == key
    assert run_git(tree, "status", "--porcelain") == before
    cli.stop()
    detached(key)
    restarted("session", "detach", thread=ROOT_B, cwd=other)
    detached(second["id"])


def test_desktop_labels_alone_do_not_grant_ownership(repo, agents, monkeypatch):
    from scientist.cli import main

    tree = linked(repo, "one")
    shared = agents(tree, "codex", "app-server")
    key = shared("session", "adopt", thread=ROOT_A)["id"]
    monkeypatch.chdir(tree)
    monkeypatch.setenv("CODEX_THREAD_ID", ROOT_A)
    monkeypatch.setenv("CODEX_SESSION_ID", ROOT_A)
    # Model-free test runner is not a Codex server descendant.
    from scientist import agent_process

    monkeypatch.setattr(agent_process, "_process", lambda pid: (1, "1", "bash", ""))
    assert main(["session", "detach", "--session", key]) == 1
    assert shared("context", thread=ROOT_A)["id"] == key
    shared("session", "detach", thread=ROOT_A)


def test_racing_desktop_conversations_get_one_claim(repo, agents):
    from concurrent.futures import ThreadPoolExecutor

    tree = linked(repo, "race")
    contenders = [(agents(tree, "codex", "app-server"), thread) for thread in (ROOT_A, ROOT_B)]

    def claim(contender):
        run, thread = contender
        try:
            return run("session", "adopt", thread=thread)
        except AssertionError as exc:
            assert "An agent is attached" in str(exc)
            return None

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(claim, contenders))
    (index,) = [i for i, result in enumerate(results) if result]
    run, thread = contenders[index]
    key = results[index]["id"]
    assert [item.id for item in SessionStore().list(strict=True)] == [key]
    assert run("context", thread=thread)["id"] == key
    run("session", "detach", thread=thread)
    detached(key)


@pytest.mark.parametrize("thread", [None, ROOT_A])
def test_foreground_cli_with_executor_keeps_process_ownership(repo, agents, thread):
    tree = linked(repo, "executor")
    foreground = agents(tree)
    key = foreground("session", "adopt", thread=thread, executor=True)["id"]
    store = SessionStore()
    assert (
        (store.root / key / "agent.lock")
        .read_text()
        .splitlines()[-1]
        .startswith(f"{foreground.pid}:")
    )
    assert foreground("context", thread=thread, executor=True)["id"] == key
    assert not list(store.root.glob(".adopt-desktop-*"))
    foreground.stop()
    detached(key)


def test_desktop_app_server_behind_executor(repo, agents):
    tree = linked(repo, "executor")
    shared = agents(tree, "codex", "app-server")
    key = shared("session", "adopt", thread=ROOT_A, executor=True)["id"]
    assert shared("context", thread=ROOT_A, executor=True)["id"] == key
    shared("session", "detach", thread=ROOT_A, executor=True)
    detached(key)


def test_standalone_executor_requires_valid_root_labels(monkeypatch):
    from scientist import agent_process
    from scientist.agent_process import DesktopAgent

    monkeypatch.setattr(agent_process.os, "getppid", lambda: 42)
    monkeypatch.setattr(agent_process, "_process", lambda pid: (1, "1", "codex-exec-server", ""))
    monkeypatch.setenv("CODEX_THREAD_ID", ROOT_A)
    monkeypatch.setenv("CODEX_SESSION_ID", ROOT_A)
    assert agent_process.current_agent() == DesktopAgent(ROOT_A)
    monkeypatch.setenv("CODEX_SESSION_ID", ROOT_B)
    assert agent_process.current_agent() is None


@pytest.mark.parametrize("replacement_desktop", [True, False])
def test_interrupted_desktop_detach_recovers_superseded_hint(
    repo, agents, monkeypatch, replacement_desktop
):
    from scientist import session_adopt
    from scientist.agent_process import DesktopAgent
    from scientist.errors import ScientistError

    tree = linked(repo, "first")
    other = linked(repo, "second")
    first = agents(tree, "codex", "app-server")
    key = first("session", "adopt", thread=ROOT_A)["id"]
    agent = DesktopAgent(ROOT_A)
    store = SessionStore()
    unlink = Path.unlink

    def fail_hint(path, *args, **kwargs):
        if path == agent.marker:
            raise OSError("interrupted detach")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(session_adopt, "current_agent", lambda: agent)
        patch.setattr(Path, "unlink", fail_hint)
        with pytest.raises(ScientistError):
            session_adopt.detach_desktop(argparse.Namespace(repo=None, repos=None, session=None))
    assert agent.marker.exists()
    detached(key)

    if replacement_desktop:
        second = agents(tree, "codex", "app-server")
        labels = {"thread": ROOT_B}
    else:
        second = agents(tree, "claude")
        labels = {}
    assert second("session", "adopt", **labels)["id"] == key
    record = (store.root / key / "agent.lock").read_bytes()
    # An ordinary read may not silently switch away from a lost binding.
    first("context", thread=ROOT_A, error="no longer owns")
    new_key = first("session", "adopt", thread=ROOT_A, cwd=other)["id"]
    assert new_key != key
    assert first("context", thread=ROOT_A, cwd=other)["id"] == new_key
    assert second("context", **labels)["id"] == key
    assert (store.root / key / "agent.lock").read_bytes() == record
    first("session", "detach", thread=ROOT_A, cwd=other)
    if replacement_desktop:
        second("session", "detach", **labels)
    else:
        second.stop()
    detached(key)


def test_desktop_hint_token_mismatch_for_same_conversation_fails_closed(repo, agents):
    from scientist.agent_process import DesktopAgent

    tree = linked(repo, "first")
    shared = agents(tree, "codex", "app-server")
    key = shared("session", "adopt", thread=ROOT_A)["id"]
    marker = DesktopAgent(ROOT_A).marker
    original = marker.read_bytes()
    data = json.loads(original)
    data["token"] = "0" * 32 if data["token"] != "0" * 32 else "1" * 32
    marker.write_text(json.dumps(data))
    try:
        shared("session", "adopt", thread=ROOT_A, error="no longer owns")
        assert marker.read_text() == json.dumps(data)
        with SessionStore().locked():
            store = SessionStore()
            assert ownership(store, store.read(key))["state"] == "attached"
    finally:
        marker.write_bytes(original)
    shared("session", "detach", thread=ROOT_A)
    detached(key)


@pytest.mark.parametrize("name", ["codex", "claude"])
def test_repository_adoption_cli(repo, agents, name):
    tree = linked(repo, "one")
    linked(repo, "two")
    (repo / "notes").mkdir()
    (repo / "notes/draft").write_text("preserve")
    before = run_git(repo, "worktree", "list", "--porcelain")
    status = run_git(repo, "status", "--porcelain")
    agent = agents(repo / "notes", name)
    result = agent("session", "adopt", "--scope", "repository")
    key = result["id"]
    assert result["scope"] == "repository" and result["workspaces"] == []
    assert agent("context")["ownership"] == {"state": "attached", "agent": name}
    assert agent("context")["research"]["mode"] == "repository"
    assert agent("workspace", "inspect")["workspaces"] == []
    assert not agent("session", "adopt", "--scope", "repository")["created"]
    agent("workspace", "create", "--experiment", "one", error="do not claim")
    agent("session", "adopt", "--scope", "repository", cwd=tree, error="primary checkout")
    agent("session", "adopt", cwd=tree, error="already attached")
    with serve(repo) as (client, _):
        assert state(client, key)["state"] == "attached"
        summary = next(s for s in client.get(CREATE).json() if s["id"] == key)
        assert summary["scope"] == "repository"
        assert client.post(CREATE + "/close?session=" + key, json={}).status_code == 409
    agent.stop()
    detached(key)
    with serve(repo) as (client, _):
        assert client.post(CREATE + "/close?session=" + key, json={}).is_success
    assert run_git(repo, "worktree", "list", "--porcelain") == before
    assert run_git(repo, "status", "--porcelain") == status
    assert not (SessionStore().root / key / "workspace.json").exists()


def test_repository_adoption_desktop_multiple_threads(repo, agents):
    add_experiment(repo, "study")  # primary intentionally on an experiment
    before = run_git(repo, "worktree", "list", "--porcelain")
    shared = agents(repo, "codex", "app-server")
    command = ("session", "adopt", "--scope", "repository")
    one = shared(*command, thread=ROOT_A)
    two = shared(*command, thread=ROOT_B)
    assert one["id"] != two["id"]
    assert "read-only" in one["warning"]
    assert shared(*command, thread=ROOT_A)["id"] == one["id"]
    shared(*command, "--session", two["id"], thread=ROOT_A, error="already attached")
    shared(*command, "--session", one["id"], thread=ROOT_B, error="already attached")
    shared.stop()
    restarted = agents(repo, "codex", "app-server")
    assert restarted("context", thread=ROOT_A)["id"] == one["id"]
    restarted("session", "detach", thread=ROOT_A)
    restarted("session", "detach", thread=ROOT_B)
    assert restarted(*command, "--session", one["id"], thread=ROOT_B)["id"] == one["id"]
    restarted("session", "detach", thread=ROOT_B)
    assert run_git(repo, "worktree", "list", "--porcelain") == before


def test_repository_scope_explicit_saved_session_and_alias(repo, agents, tmp_path):
    linked(repo, "one")
    config = tmp_path / "repos.toml"
    config.write_text(f'[repositories]\nlab = "{repo}"\n')
    with serve({"lab": repo}) as (client, _):
        response = client.post(
            CREATE + "?repo=lab",
            json={
                "name": "Repository",
                "scope": "repository",
                "experiment": "one",
            },
        )
        response.raise_for_status()
        key = response.json()["id"]
    cli = agents(repo)
    cmd = ("--repos", str(config), "session", "adopt", "--scope", "repository")
    result = cli(*cmd, "--session", key)
    assert not result["created"]
    context = cli("context")
    assert context["scope"] == "repository"
    assert context["research"]["focus"] == "one"
    assert context["research"]["mode"] == "single"
    assert cli("workspace", "inspect")["workspaces"] == []
    with serve({"lab": repo}) as (client, _):
        response = client.post(
            "/api/explorer/research?session=" + key + "&revision=1",
            json={"experiments": []},
        )
        assert response.json() == {"revision": 2}
        assert client.get("/api/explorer/context?session=" + key).json()["scope"] == "repository"
    assert cli("context")["research"]["selected"] == []
    assert cli("context")["scope"] == "repository"
    cli.stop()
    detached(key)


def test_repository_scope_record_and_legacy_format(repo, agents):
    tree = linked(repo, "one")
    # A large graph should still have an empty adoption selection and no claims.
    for index in range(100):
        run_git(repo, "branch", f"experiments/extra-{index}", "experiments/one")
    first = agents(tree)
    old = first("session", "adopt")
    store = SessionStore()
    raw = json.loads((store.root / old["id"] / "context.json").read_text())
    assert raw["version"] == 1 and "scope" not in raw
    assert store.read(old["id"]).scope == "experiment"
    before = run_git(repo, "worktree", "list", "--porcelain")
    second = agents(repo, "claude")
    new = second("session", "adopt", "--scope", "repository")
    raw = json.loads((store.root / new["id"] / "context.json").read_text())
    assert raw["version"] == 2 and raw["scope"] == "repository"
    assert second("context")["research"]["selected"] == []
    assert second("context")["workspaces"] == []
    assert run_git(repo, "worktree", "list", "--porcelain") == before
    first.stop()
    second.stop()
    detached(old["id"])
    detached(new["id"])


@pytest.mark.parametrize("change", ["none", "selection", "owner"])
def test_repository_adoption_releases_lock_and_rechecks_session(repo, agents, monkeypatch, change):
    import fcntl

    from scientist import session_adopt
    from scientist.agent_process import DesktopAgent
    from scientist.session_owner import SessionConflict, desktop_record
    from scientist.session_store import Research

    add_experiment(repo, "one")
    with serve(repo) as (client, _):
        key = client.post(
            CREATE, json={"name": "Repo", "scope": "repository", "experiment": "one"}
        ).json()["id"]
    store = SessionStore()
    agent = DesktopAgent(ROOT_A)
    competitor = DesktopAgent(ROOT_B)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(session_adopt, "current_agent", lambda: agent)
    resolve = Research.resolve

    def verify_unlocked(self, repository):
        # A competing client must be able to acquire the global session lock
        # even while adoption resolves pinned Git evidence.
        with (store.root / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            current = store.read(key)
            if change == "selection":
                current.research = Research(experiments=[])
                current.revision += 1
                store.save(current)
            elif change == "owner":
                session_adopt._start_desktop(store, competitor, current, None)
        return resolve(self, repository)

    monkeypatch.setattr(Research, "resolve", verify_unlocked)
    args = argparse.Namespace(
        repo=None, repos=None, scope="repository", experiment=None, name=None, session=key
    )
    if change == "none":
        assert session_adopt.adopt(args)["id"] == key
        assert desktop_record(store, store.read(key))[1] == ROOT_A
    else:
        message = "Session changed" if change == "selection" else "An agent is attached"
        with pytest.raises(SessionConflict, match=message):
            session_adopt.adopt(args)
        assert not agent.marker.exists()
        if change == "selection":
            assert store.read(key).revision == 2
            assert ownership(store, store.read(key))["state"] == "detached"
        else:
            assert desktop_record(store, store.read(key))[1] == ROOT_B
