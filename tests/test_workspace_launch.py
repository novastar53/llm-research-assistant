"""Offline agent launches against real disposable Git worktrees."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import add_experiment, advance_branch, run_git
from test_navigation import serve
from test_session_worktrees import session

from scientist.session_store import SessionStore


@pytest.fixture
def launch(repo, tmp_path, monkeypatch):
    for key in (
        "SCIENTIST_SESSION",
        "SCIENTIST_OWNER_SESSION",
        "SCIENTIST_ATTACHMENT_ID",
        "SCIENTIST_REPOS",
    ):
        monkeypatch.delenv(key, raising=False)
    agent = tmp_path / "codex"
    agent.write_text(f"""#!{sys.executable}
import json, os, subprocess, sys
def call(*args):
    return subprocess.check_output(args, text=True).strip()
print(json.dumps(dict(
    path=os.getcwd(), mode=os.environ["SCIENTIST_WORKSPACE_MODE"],
    conflict=os.environ.get("SCIENTIST_WORKSPACE_CONFLICT"),
    branch=call("git", "branch", "--show-current"), sha=call("git", "rev-parse", "HEAD"),
    context=json.loads(call(sys.executable, "-m", "scientist.cli", "context")),
)))
""")
    agent.chmod(0o700)

    def run(key, mode="auto", *args, error=None, executable=agent):
        command = [
            sys.executable,
            "-m",
            "scientist.cli",
            "session",
            "attach",
            key,
            "--agent",
            str(executable),
            "--workspace",
            mode,
            *args,
        ]
        result = subprocess.run(
            command,
            cwd=repo,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        )
        if error:
            assert result.returncode == 1 and error in result.stderr and not result.stdout, result
            return result.stderr
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    return run


def test_legacy_resume_and_conflicting_agent(repo, tmp_path, launch):
    tip = add_experiment(repo, "study")
    run_git(repo, "checkout", "main")
    original = tmp_path.resolve() / "linked checkout 雪"
    run_git(repo, "worktree", "add", str(original), "experiments/study")
    (original / ".DS_Store").write_text("keep")
    with serve(repo) as (client, _):
        a, b = (session(client, experiment="study") for _ in range(2))
    before = run_git(repo, "worktree", "list", "--porcelain")
    first = launch(a)
    assert first["mode"] == "branch" and first["path"] == str(original)
    assert first["branch"] == "experiments/study" and first["sha"] == tip
    (original / "draft").write_text("unfinished")
    assert launch(a) == first
    assert a in launch(b, error="--workspace review")
    review = launch(b, "review")
    assert review["mode"] == "review" and review["conflict"] == "1"
    assert review["path"] == str(repo.resolve()) and review["context"]["id"] == b
    assert SessionStore().read(b).existing_workspace is None
    assert run_git(repo, "worktree", "list", "--porcelain") == before
    assert (original / "draft").read_text() == "unfinished"


def test_resume_after_selection_change_and_reject_switch(repo, launch):
    add_experiment(repo, "one")
    add_experiment(repo, "two")
    run_git(repo, "checkout", "main")
    with serve(repo) as (client, _):
        key = session(client, experiment="one")
    store = SessionStore()
    path = store.root.parent.resolve() / "workspaces" / key
    launch(key, "auto", "--expect-revision", "2", error="Session changed")
    assert launch(key, "repository")["branch"] == "main"
    assert not path.exists()
    first = launch(key)
    assert first["path"] == str(path)
    (path / "draft").write_text("keep")
    with store.locked():
        item = store.read(key)
        item.research.experiments = []
        item.research.focus = None
        item.revision += 1
        store.save(item)
    resumed = launch(key, "auto", "--expect-revision", "2")
    assert resumed["context"]["research"]["mode"] == "repository"
    assert resumed["path"] == str(path) and resumed["branch"] == "experiments/one"
    launch(key, "experiment", "--experiment", "two", error="different workspace")
    run_git(path, "switch", "experiments/two")
    launch(key, error="changed branch")
    assert (path / "draft").read_text() == "keep"
    assert run_git(repo, "branch", "--show-current").strip() == "main"


def test_snapshot_is_exact_and_never_retargets(repo, launch, tmp_path):
    pin = add_experiment(repo, "study")
    tip = advance_branch(repo, "experiments/study", "blog.md", "later")
    with serve(repo) as (client, _):
        key = session(client, experiment="study", commit=pin)
    first = launch(key)
    assert first["mode"] == "snapshot" and not first["branch"] and first["sha"] == pin
    assert launch(key) == first
    source = Path(first["path"])
    run_git(source, "switch", "--detach", tip)
    launch(key, error="snapshot changed")
    run_git(repo, "worktree", "move", str(source), str(tmp_path / "renamed"))
    launch(key, error="missing or moved")
    assert not source.exists()


def test_explicit_branch_independent_of_comparison(repo, launch):
    selected = [dict(id=k, commit=add_experiment(repo, k)) for k in ("one", "two")]
    add_experiment(repo, "three")
    run_git(repo, "checkout", "main")
    with serve(repo) as (client, _):
        empty = session(client)
        key = session(client, research={"experiments": selected, "focus": "two"})
    for saved in (empty, key):
        assert launch(saved)["mode"] == "repository"
    assert len(run_git(repo, "worktree", "list").splitlines()) == 1
    launch(key, "experiment", error="use --workspace experiment")
    launch(key, "experiment", "--experiment", "../three", error="valid experiment ID")
    result = launch(key, "experiment", "--experiment", "three")
    assert result["branch"] == "experiments/three"
    evidence = result["context"]["research"]
    assert evidence["focus"] == "two"
    assert [s["commit"] for s in evidence["selected"]] == [s["commit"] for s in selected]
    assert launch(key) == result


def test_block_primary_and_failed_launch_releases_lock(repo, launch, tmp_path):
    add_experiment(repo, "study")
    with serve(repo) as (client, _):
        key = session(client, experiment="study")
    launch(key, error="primary checkout")
    assert SessionStore().read(key).existing_workspace is None
    run_git(repo, "checkout", "main")
    broken = tmp_path / "claude"
    broken.write_text("#!/missing-interpreter\n")
    broken.chmod(0o700)
    launch(key, executable=broken, error="cannot launch")
    assert launch(key)["branch"] == "experiments/study"
    assert len(run_git(repo, "worktree", "list").splitlines()) == 2


def test_conflict_does_not_launch_or_prompt_for_another_checkout(
    repo, launch, monkeypatch, tmp_path
):
    from scientist.cli import main

    add_experiment(repo, "study")
    with serve(repo) as (client, _):
        key = session(client, experiment="study")
    store = SessionStore()

    class Terminal:
        def isatty(self):
            return True

        def readline(self):
            pytest.fail("Must not prompt to launch in a different checkout")

    monkeypatch.chdir(repo)
    monkeypatch.setattr(sys, "stdin", Terminal())
    monkeypatch.setattr(os, "execve", lambda *_: pytest.fail("Must not launch"))
    args = ["session", "attach", key, "--agent", str(tmp_path / "codex"), "--workspace", "auto"]
    assert main(args) == 1
    assert store.read(key).existing_workspace is None
    assert len(run_git(repo, "worktree", "list").splitlines()) == 1
    for mode in ("repository", "review"):
        launch(key, mode, error="primary checkout is on an experiment branch")


def workspace(repo, *args, error=None):
    result = subprocess.run(
        [sys.executable, "-m", "scientist.cli", "workspace", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
    )
    if error:
        assert result.returncode == 1 and error in result.stderr and not result.stdout, result
        return
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_reclaim_managed_checkout_in_place(repo, launch):
    from test_research_sessions import CREATE

    add_experiment(repo, "study")
    run_git(repo, "checkout", "main")
    with serve(repo) as (client, _):
        first, second, third = [session(client, experiment="study") for _ in range(3)]
        path = Path(launch(first)["path"])
        inventory = run_git(repo, "worktree", "list", "--porcelain")
        assert first in launch(second, error="claimed by another session")
        assert client.post(CREATE + "/close?session=" + first, json={}).is_success
        free = workspace(repo, "list", "--audit")[1]
        assert free["storage"] == "session" and free["session_id"] is None
        assert not free["reuse"]["blocked"]
        reopened = launch(second)
        assert reopened["path"] == str(path) and not reopened["conflict"]
        assert reopened["mode"] == "branch"
        assert workspace(repo, "inspect", "--session", second)["session_id"] == second
        assert workspace(repo, "list")[1]["session_id"] == second
        assert second in launch(third, error="claimed by another session")
        (path / "draft").write_text("unfinished")
        assert launch(second) == reopened
        assert client.post(CREATE + "/close?session=" + second, json={}).is_success
        launch(third, error="review tracked")
        assert (path / "draft").read_text() == "unfinished"
        (path / "draft").unlink()
        row = workspace(repo, "create", "--experiment", "study", "--session", third)
        assert row["session_id"] == third and row["storage"] == "session" and not row["created"]
        assert row["path"] == str(path) and launch(third)["path"] == str(path)
        assert run_git(repo, "worktree", "list", "--porcelain") == inventory


@pytest.mark.parametrize("detached", [False, True])
def test_manual_creation_binds_before_first_launch(repo, launch, detached):
    pin = add_experiment(repo, "study")
    later = advance_branch(repo, "experiments/study", "blog.md", "new")
    add_experiment(repo, "other")
    run_git(repo, "checkout", "main")
    with serve(repo) as (client, _):
        key = session(client, experiment="study", commit=pin if detached else later)
    args = ["create", "--experiment", "study", "--session", key]
    if detached:
        args.extend(["--revision", pin])
    row = workspace(repo, *args)
    path = Path(row["path"])
    claim = SessionStore().read(key).existing_workspace
    assert claim and claim.directory_id == (path.stat().st_dev, path.stat().st_ino)
    assert claim.branch == row["branch"] and claim.snapshot == (pin if detached else None)
    if detached:
        run_git(path, "switch", "--detach", later)
        error = "snapshot changed"
    else:
        run_git(path, "switch", "experiments/other")
        error = "changed branch"
    workspace(repo, "inspect", "--session", key, error=error)
    workspace(repo, *args, error=error)
    launch(key, error=error)
    assert SessionStore().read(key).existing_workspace == claim


def test_unrecorded_managed_checkout_cannot_silently_retarget(repo, launch):
    add_experiment(repo, "study")
    add_experiment(repo, "other")
    run_git(repo, "checkout", "main")
    with serve(repo) as (client, _):
        key = session(client, experiment="study")
        claimant = session(client, experiment="other")
    path = SessionStore().root.parent.resolve() / "workspaces" / key
    run_git(repo, "worktree", "add", str(path), "experiments/other")
    launch(key, error="target is unverified")
    assert key in launch(claimant, error="claimed by another session")
    assert SessionStore().read(key).existing_workspace is None
    # Explicit confirmation is allowed when research and working branch differ.
    workspace(repo, "create", "--experiment", "other", "--session", key)
    assert launch(key)["branch"] == "experiments/other"


def test_only_one_session_can_reclaim_managed_checkout(repo, launch):
    from test_research_sessions import CREATE

    add_experiment(repo, "study")
    run_git(repo, "checkout", "main")
    with serve(repo) as (client, _):
        first, a, b = [session(client, experiment="study") for _ in range(3)]
        path = Path(launch(first)["path"])
        assert client.post(CREATE + "/close?session=" + first, json={}).is_success

    run_git(repo, "worktree", "lock", str(path))
    launch(a, error="locked")
    run_git(repo, "worktree", "unlock", str(path))
    (repo / ".git/info/exclude").write_text("local-output\n")
    (path / "local-output").write_text("unpublished")
    launch(a, error="review tracked")
    assert (path / "local-output").read_text() == "unpublished"
    (path / "local-output").unlink()
    jobs = [
        subprocess.Popen(
            [
                sys.executable,
                "-m",
                "scientist.cli",
                "workspace",
                "create",
                "--session",
                key,
                "--experiment",
                "study",
            ],
            cwd=repo,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        )
        for key in (a, b)
    ]
    results = [job.communicate(timeout=30) for job in jobs]
    assert sorted(job.returncode for job in jobs) == [0, 1], results
    winner = next(json.loads(out)["session_id"] for out, _ in results if out)
    assert winner in (a, b)
    assert any("claimed by another session" in err and winner in err for _, err in results)
    assert workspace(repo, "list", "--audit")[1]["session_id"] == winner
    assert launch(winner)["path"] == str(path)
    assert len(run_git(repo, "worktree", "list").splitlines()) == 2


def test_duplicate_experiment_checkout_prevents_resuming_owner(repo, launch, tmp_path):
    add_experiment(repo, "study")
    run_git(repo, "checkout", "main")
    with serve(repo) as (client, _):
        key = session(client, experiment="study")
        first = launch(key)
        duplicate = tmp_path / "duplicate"
        run_git(repo, "worktree", "add", "--force", str(duplicate), "experiments/study")
        launch(key, error="multiple checkouts")
        assert Path(first["path"]).exists() and duplicate.exists()
        row = client.get("/api/explorer/workspaces/branches").json()[0]
        assert row["state"] == "blocked" and len(row["paths"]) == 2


def test_branch_reservation_survives_manual_switch(repo, launch):
    add_experiment(repo, "study")
    add_experiment(repo, "other")
    run_git(repo, "checkout", "main")
    with serve(repo) as (client, _):
        first, second, third = [session(client, experiment="study") for _ in range(3)]
        checkout = Path(launch(first)["path"])
        run_git(checkout, "switch", "experiments/other")
        launch(second, error="claimed by another session")
        launch(third, "experiment", "--experiment", "other", error="claimed by another session")
        rows = {
            row["experiment"]: row for row in client.get("/api/explorer/workspaces/branches").json()
        }
        assert rows["study"]["state"] == "blocked" and rows["other"]["state"] == "blocked"
        assert rows["study"]["session"]["id"] == rows["other"]["session"]["id"] == first


def test_resume_blocks_local_activity_and_retains_reservation(repo, launch):
    from scientist.branch_workspaces import branch_workspaces
    from scientist.repository import ResearchRepository
    from scientist.workspace_activity import local_activity

    add_experiment(repo, "study")
    run_git(repo, "switch", "main")
    with serve(repo) as (client, _):
        key = session(client, experiment="study")
    path = Path(launch(key)["path"])
    store = SessionStore()
    claim = store.read(key).existing_workspace
    with subprocess.Popen(
        [sys.executable, "-c", "import time; print('ready', flush=True); time.sleep(30)"],
        cwd=path,
        stdout=subprocess.PIPE,
    ) as child:
        try:
            assert child.stdout.readline() == b"ready\n"
            activity = local_activity()
            if activity.status(path) != "in_use" and not activity.complete:
                pytest.skip("System lsof unavailable or incomplete")
            assert activity.status(path) == "in_use"
            (row,) = branch_workspaces(store, ResearchRepository(repo))
            assert row["state"] == "blocked" and row["activity"] == "in_use"
            launch(key, error="local process is using this checkout")
            assert store.read(key).existing_workspace == claim
        finally:
            child.terminate()
    assert launch(key)["path"] == str(path)


def test_configured_checkout_is_protected_from_initial_claim_and_resume(
    repo, launch, tmp_path, monkeypatch
):
    from scientist.branch_workspaces import branch_workspaces
    from scientist.repository import ResearchRepository

    add_experiment(repo, "study")
    run_git(repo, "switch", "main")
    path = tmp_path / "legacy"
    run_git(repo, "worktree", "add", str(path), "experiments/study")
    config = tmp_path / "repos.toml"
    config.write_text(f'[repositories]\nlab = "{repo}"\nother = "{path}"\n')
    with serve(repo) as (client, _):
        key = session(client, experiment="study")
    store = SessionStore()
    monkeypatch.setenv("SCIENTIST_REPOS", str(config))
    (row,) = branch_workspaces(store, ResearchRepository(repo), (repo, path))
    assert row["state"] == "blocked" and "configured repository" in row["reason"]
    workspace(
        repo, "create", "--session", key, "--experiment", "study", error="configured repository"
    )
    launch(key, error="configured repository")
    assert store.read(key).existing_workspace is None

    monkeypatch.delenv("SCIENTIST_REPOS")
    assert launch(key)["path"] == str(path)
    claim = store.read(key).existing_workspace
    monkeypatch.setenv("SCIENTIST_REPOS", str(config))
    (row,) = branch_workspaces(store, ResearchRepository(repo), (repo, path))
    assert row["state"] == "blocked" and row["session"]["id"] == key
    launch(key, error="configured repository")
    assert store.read(key).existing_workspace == claim


def test_repository_scope_auto_launch_does_not_claim_selection(repo, launch):
    add_experiment(repo, "study")
    run_git(repo, "switch", "main")
    with serve(repo) as (client, _):
        response = client.post(
            "/api/explorer/sessions",
            json={
                "name": "Repository",
                "scope": "repository",
                "experiment": "study",
            },
        )
        response.raise_for_status()
        key = response.json()["id"]
    before = run_git(repo, "worktree", "list", "--porcelain")
    result = launch(key)
    assert result["mode"] == "repository"
    assert result["path"] == str(repo)
    assert result["context"]["scope"] == "repository"
    assert result["context"]["research"]["focus"] == "study"
    assert SessionStore().read(key).existing_workspace is None
    launch(key, "experiment", "--experiment", "study", error="without claiming")
    assert run_git(repo, "worktree", "list", "--porcelain") == before
