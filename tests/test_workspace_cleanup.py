"""Real Git cleanup tests. Only pytest's disposable session storage is used."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conftest import add_experiment, init_repo, run_git
from test_navigation import serve
from test_research_sessions import CREATE
from test_session_owner import agents, ready  # noqa: F401
from test_session_worktrees import session

from scientist.cli import main
from scientist.git import Git
from scientist.session_store import SessionStore

CLEAN = "/api/explorer/workspaces/cleanup"


@pytest.fixture
def cli(repo, capsys, monkeypatch):
    monkeypatch.chdir(repo)
    for name in ("SCIENTIST_SESSION", "SCIENTIST_OWNER_SESSION", "SCIENTIST_REPOS"):
        monkeypatch.delenv(name, raising=False)

    def invoke(*args, error=None):
        status = main(["workspace", *args])
        output = capsys.readouterr()
        if error:
            assert status == 1 and error in output.err and not output.out, output
            return
        assert status == 0, output.err
        return json.loads(output.out)

    return invoke


@pytest.fixture
def lab(repo, cli):
    tip = add_experiment(repo, "study")
    run_git(repo, "switch", "main")
    with serve(repo) as (client, _):
        key = session(client, experiment="study")
        path = Path(cli("create", "--session", key, "--experiment", "study")["path"])
        yield client, key, path, tip


def close(client, key, token=None):
    body = {}
    if token:
        session = next(s for s in client.get(CREATE).json() if s["id"] == key)
        body = {"expected_update": session["updated_at"], "cleanup_token": token}
    return client.post(CREATE + "/close?session=" + key, json=body)


def proposal(client, key):
    result = client.get(CLEAN + "?session=" + key)
    result.raise_for_status()
    return result.json()


def removal(plan):
    return {k: plan[k] for k in ("session", "token")}


def test_cli_keep_and_remove_preserves_git_and_never_infers_target(repo, lab, cli, monkeypatch):
    client, key, path, tip = lab
    assert client.get(CLEAN).json() == []
    cli("cleanup", "--session", key, error="still open")
    assert close(client, key).is_success
    monkeypatch.setenv("SCIENTIST_SESSION", key)
    cli("cleanup", error="explicit")
    cli("cleanup", "--session", "../main", error="invalid")
    (plan,) = cli("cleanup", "--dry-run")
    assert plan == cli("cleanup", "--session", key, "--dry-run")
    assert plan["session"] == key and plan["commit"] == tip and plan["token"]
    assert path.is_dir() and not (SessionStore().root / key).exists()
    assert cli("cleanup", "--session", key)["removed"]
    assert not path.exists() and cli("cleanup", "--dry-run") == []
    assert run_git(repo, "rev-parse", "experiments/study").strip() == tip
    assert run_git(repo, "branch", "--show-current").strip() == "main"
    cli("cleanup", "--session", key, error="No unique")


def test_close_and_remove_is_bound_to_preview_and_update(repo, lab):
    client, key, path, tip = lab
    old = proposal(client, key)
    assert close(client, key, "0" * 64).status_code == 409
    stamp = client.get(CREATE).json()[0]["updated_at"]
    assert client.post(
        CREATE + "/rename?session=" + key, json={"name": "New", "expected_update": stamp}
    ).is_success
    assert close(client, key, old["token"]).status_code == 409
    assert path.exists()
    new = proposal(client, key)
    assert close(client, key, new["token"]).is_success
    assert not path.exists() and client.get(CREATE).json() == client.get(CLEAN).json() == []
    assert run_git(repo, "rev-parse", "experiments/study").strip() == tip


@pytest.mark.parametrize(
    "kind",
    [
        "untracked",
        "ignored",
        "metadata",
        "modified",
        "staged",
        "hidden",
        "locked",
        "operation",
        "branch",
        "advanced",
    ],
)
def test_change_after_preview_keeps_session_and_files(repo, lab, kind):
    client, key, path, _ = lab
    plan = proposal(client, key)
    target = path / "README.md"
    if kind in ("untracked", "ignored", "metadata"):
        target = path / (".DS_Store" if kind == "metadata" else "results.local")
        if kind == "ignored":
            (repo / ".git/info/exclude").write_text("results.local\n")
        target.write_text("keep")
    elif kind in ("modified", "staged", "hidden", "advanced"):
        if kind == "hidden":
            run_git(path, "update-index", "--assume-unchanged", target.name)
        target.write_text("keep")
        if kind in ("staged", "advanced"):
            run_git(path, "add", target.name)
        if kind == "advanced":
            run_git(path, "commit", "-m", "new work")
    elif kind == "locked":
        run_git(repo, "worktree", "lock", str(path))
    elif kind == "operation":
        (Path(run_git(path, "rev-parse", "--absolute-git-dir").strip()) / "MERGE_HEAD").touch()
    else:
        run_git(path, "switch", "-c", "other")
    before = target.read_bytes()
    assert close(client, key, plan["token"]).status_code == 409
    assert target.read_bytes() == before and SessionStore().read(key).existing_workspace
    if kind != "advanced":
        assert "blocked" in proposal(client, key)
    assert close(client, key).is_success
    (retained,) = client.get(CLEAN).json()
    if kind != "advanced":
        assert retained.get("blocked") and "token" not in retained


def test_reuse_protects_session_and_invalidates_previous_owner(lab, cli):
    client, key, path, _ = lab
    assert close(client, key).is_success
    (old,) = client.get(CLEAN).json()
    second = session(client, experiment="study")
    assert cli("create", "--session", second, "--experiment", "study")["path"] == str(path)
    assert client.get(CLEAN).json() == []
    assert client.post(CLEAN, json=removal(old)).status_code == 409
    assert close(client, second).is_success
    assert client.post(CLEAN, json=removal(old)).status_code == 409
    (current,) = client.get(CLEAN).json()
    assert current["session"] == second and path.exists()
    assert client.post(CLEAN, json=removal(current)).is_success
    assert not path.exists()


def test_snapshot_preserves_new_and_reflog_only_commits(repo, cli):
    tip = add_experiment(repo, "study")
    with serve(repo) as (client, _):
        key = session(client, experiment="study")
        path = Path(
            cli("create", "--session", key, "--experiment", "study", "--revision", tip)["path"]
        )
        original = proposal(client, key)
        run_git(path, "commit", "--allow-empty", "-m", "unpublished")
        unpublished = run_git(path, "rev-parse", "HEAD").strip()
        assert "blocked" in proposal(client, key)
        run_git(path, "switch", "--detach", tip)
        assert "blocked" in proposal(client, key)
        assert close(client, key, original["token"]).is_error
        run_git(repo, "branch", "saved", unpublished)
        assert close(client, key, proposal(client, key)["token"]).is_success
        assert run_git(repo, "rev-parse", "saved").strip() == unpublished


def test_existing_and_unverified_checkouts_are_preserved(repo, tmp_path, cli):
    add_experiment(repo, "study")
    run_git(repo, "switch", "main")
    legacy = tmp_path / "legacy"
    run_git(repo, "worktree", "add", str(legacy), "experiments/study")
    with serve(repo) as (client, _):
        key = session(client, experiment="study")
        cli("create", "--session", key, "--experiment", "study")
        assert client.get(CLEAN + "?session=" + key).is_error
        assert close(client, key, "a" * 64).is_error
        assert close(client, key).is_success
        assert client.get(CLEAN).json() == []
        orphan = SessionStore().root.parent / "workspaces" / key
        run_git(repo, "worktree", "add", "--detach", str(orphan), "HEAD")
        assert "blocked" in client.get(CLEAN).json()[0]
        cli("cleanup", "--session", key, error="No unique")
        assert orphan.is_dir() and legacy.is_dir()


def test_remove_does_not_lose_session_on_git_failure(lab, monkeypatch):
    client, key, path, _ = lab
    token = proposal(client, key)["token"]
    original = Git.run

    def fail(git, *args, **kw):
        if "remove" in args:
            assert "--force" not in args
            return original(git, "rev-parse", "--verify", "does-not-exist")
        return original(git, *args, **kw)

    monkeypatch.setattr(Git, "run", fail)
    assert close(client, key, token).status_code == 409
    assert path.exists() and SessionStore().read(key).existing_workspace


def test_active_agent_blocks_both_close_actions(lab, agents):  # noqa: F811
    client, key, path, _ = lab
    plan = proposal(client, key)
    agent = agents(key)
    assert ready(agent) == key
    assert client.get(CLEAN + "?session=" + key).is_error
    assert close(client, key, plan["token"]).is_error
    assert close(client, key).is_error
    assert path.is_dir()


def test_cleanup_guards_aliases_and_only_one_concurrent_removal(repo, tmp_path, lab):
    client, key, path, _ = lab
    assert close(client, key).is_success
    other = init_repo(tmp_path / "other")
    with serve({"lab": repo, "other": other}) as (c, _):
        url = CLEAN + "?repo=lab"
        (plan,) = c.get(url).json()
        body = removal(plan)
        assert c.get(CLEAN + "?repo=other").json() == []
        assert c.post(CLEAN + "?repo=other", json=body).is_error
        assert c.post(url, json={**body, "path": str(other)}).is_error
        assert c.post(url, json=body, headers={"Origin": "https://example.org"}).status_code == 403
        assert c.post(url, content="{}").status_code == 415
        assert c.request("GET", url, json=body).is_error
        assert path.exists()
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: c.post(url, json=body), range(2)))
        assert sorted(r.status_code for r in results) == [200, 409]
        assert not path.exists() and other.is_dir()


@pytest.mark.parametrize("late_change", ["ignored", "branch", "commit"])
def test_recheck_after_status_scan(repo, lab, monkeypatch, late_change):
    client, key, path, _ = lab
    (repo / ".git/info/exclude").write_text("late-output/\n")
    plan = proposal(client, key)
    original = Git.run
    changed = False

    def change_after_scan(git, *args, **kw):
        nonlocal changed
        result = original(git, *args, **kw)
        if "status" in args and not changed:
            changed = True
            if late_change == "ignored":
                (path / "late-output").mkdir()
                (path / "late-output/weights").write_text("keep")
            elif late_change == "branch":
                run_git(path, "switch", "-c", "other")
            else:
                run_git(path, "commit", "--allow-empty", "-m", "new work")
        return result

    monkeypatch.setattr(Git, "run", change_after_scan)
    assert close(client, key, plan["token"]).status_code == 409
    assert changed and path.exists() and SessionStore().read(key).existing_workspace
    if late_change == "ignored":
        assert (path / "late-output/weights").read_text() == "keep"


def test_configured_checkout_and_moved_workspace_are_protected(repo, lab, tmp_path):
    client, key, path, _ = lab
    assert close(client, key).is_success
    (plan,) = client.get(CLEAN).json()
    with serve({"lab": repo, "other": path}) as (configured, _):
        url = CLEAN + "?repo=lab"
        assert "configured" in configured.get(url).json()[0]["blocked"]
        assert configured.post(url, json=removal(plan)).is_error
    moved = tmp_path / "relocated"
    run_git(repo, "worktree", "move", str(path), str(moved))
    assert "blocked" in client.get(CLEAN).json()[0]
    assert client.post(CLEAN, json=removal(plan)).is_error
    assert moved.is_dir()


@pytest.mark.parametrize("source", ["explicit", "environment", "default"])
def test_cli_protects_all_configured_checkouts(repo, lab, tmp_path, monkeypatch, capsys, source):
    client, key, path, _ = lab
    assert close(client, key).is_success
    monkeypatch.setenv("HOME", str(tmp_path))
    config = tmp_path / "repos.toml"
    flags = []
    if source == "explicit":
        flags = ["--repos", str(config), "--repo", "@lab"]
    elif source == "environment":
        monkeypatch.setenv("SCIENTIST_REPOS", str(config))
        flags = ["--repo", str(repo)]
    else:
        config = tmp_path / ".config/scientist/repos.toml"
        config.parent.mkdir(parents=True)
    config.write_text(f'[repositories]\nlab = "{repo}"\nother = "{path}"\n')
    args = [*flags, "workspace", "cleanup", "--session", key]
    assert main([*args, "--dry-run"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert "configured" in plan.get("blocked", "") and "token" not in plan
    assert main(args) == 1 and "configured" in capsys.readouterr().err
    assert path.is_dir()


@pytest.mark.parametrize("namespace", ["worktree", "bisect", "rewritten"])
def test_private_ref_protects_commit_outside_head_history(lab, cli, namespace):
    client, key, path, _ = lab
    plan = proposal(client, key)
    commit = run_git(path, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "private").strip()
    ref = f"refs/{namespace}/unsaved"
    run_git(path, "update-ref", ref, commit)
    assert close(client, key, plan["token"]).status_code == 409
    assert close(client, key).is_success
    cli("cleanup", "--session", key, error="worktree-specific")
    assert run_git(path, "rev-parse", ref).strip() == commit
    run_git(path, "branch", "saved", ref)
    run_git(path, "update-ref", "-d", ref)
    assert cli("cleanup", "--session", key)["removed"]


@pytest.mark.parametrize("change", ["ignored", "private_ref"])
def test_final_checks_follow_session_lock_and_ownership_check(repo, lab, monkeypatch, change):
    client, key, path, _ = lab
    (repo / ".git/info/exclude").write_text("late.local\n")
    plan = proposal(client, key)
    original = SessionStore.list
    scans = 0

    def on_ownership_check(store, **kwargs):
        nonlocal scans
        sessions = original(store, **kwargs)
        if kwargs.get("strict"):
            scans += 1
            if scans == 2:  # First scan previews, second holds the final store lock.
                if change == "ignored":
                    (path / "late.local").write_text("keep")
                else:
                    run_git(path, "update-ref", "refs/worktree/late", "HEAD")
        return sessions

    monkeypatch.setattr(SessionStore, "list", on_ownership_check)
    assert close(client, key, plan["token"]).status_code == 409
    assert scans == 2 and path.is_dir() and SessionStore().read(key).existing_workspace
    if change == "ignored":
        assert (path / "late.local").read_text() == "keep"


def test_warning_and_missing_proof_block_a_previously_reviewed_plan(lab, monkeypatch):
    client, key, path, _ = lab
    assert close(client, key).is_success
    (plan,) = client.get(CLEAN).json()
    original = Git.run

    def warn(git, *args, **kw):
        result = original(git, *args, **kw)
        if "status" in args:
            result.stderr = b"warning: private file unreadable"
        return result

    with monkeypatch.context() as patch:
        patch.setattr(Git, "run", warn)
        assert client.post(CLEAN, json=removal(plan)).is_error
        assert "private file" not in client.get(CLEAN).json()[0]["blocked"]
    (SessionStore().root.parent / "closed-workspaces" / (key + ".json")).unlink()
    assert "blocked" in client.get(CLEAN).json()[0]
    assert client.post(CLEAN, json=removal(plan)).is_error
    assert path.is_dir()


@pytest.fixture
def legacy(repo, tmp_path, cli, monkeypatch):
    from scientist.workspace_activity import Activity

    monkeypatch.setattr(
        "scientist.workspace_cleanup.local_activity", lambda: Activity(complete=True)
    )
    tip = add_experiment(repo, "study")
    run_git(repo, "switch", "main")
    path = tmp_path / "old worktree"
    run_git(repo, "worktree", "add", str(path), "experiments/study")
    with serve(repo) as (client, _):
        yield client, path, tip


def legacy_plan(client):
    (plan,) = client.get(CLEAN + "?include_unclaimed=true").json()
    return plan


def legacy_removal(plan):
    return {"path": plan["path"], "token": plan["token"], "confirm_unused": True}


def test_unclaimed_preview_and_remove(repo, legacy, cli):
    client, path, tip = legacy
    assert client.get(CLEAN).json() == []
    plan = legacy_plan(client)
    assert plan["session"] is None and plan["kind"] == "unclaimed"
    assert plan["path"] == str(path) and plan["commit"] == tip
    assert plan["activity"] == "no_activity_detected" and plan["warning"]
    assert cli("cleanup", "--dry-run", "--include-unclaimed") == [plan]
    assert (
        client.post(CLEAN, json={**legacy_removal(plan), "confirm_unused": False}).status_code
        >= 400
    )
    cli("cleanup", "--path", str(path), "--token", plan["token"], error="confirm-unused")
    assert path.exists()
    assert cli("cleanup", "--path", str(path), "--token", plan["token"], "--confirm-unused")[
        "removed"
    ]
    assert not path.exists()
    assert run_git(repo, "rev-parse", "experiments/study").strip() == tip


@pytest.mark.parametrize(
    "change", ["ignored", "untracked", "modified", "locked", "commit", "active", "claimed"]
)
def test_unclaimed_removal_rechecks(repo, legacy, cli, monkeypatch, change):
    from scientist.workspace_activity import Activity

    client, path, _ = legacy
    plan = legacy_plan(client)
    if change == "ignored":
        (repo / ".git/info/exclude").write_text("cache\n")
        (path / "cache").write_text("preserve")
    elif change == "untracked":
        (path / ".DS_Store").write_text("preserve")
    elif change == "modified":
        (path / "README.md").write_text("preserve")
    elif change == "locked":
        run_git(repo, "worktree", "lock", str(path))
    elif change == "commit":
        run_git(path, "commit", "--allow-empty", "-m", "new evidence")
    elif change == "active":
        monkeypatch.setattr(
            "scientist.workspace_cleanup.local_activity",
            lambda: Activity(frozenset({path / "README.md"}), True),
        )
    else:
        key = session(client, experiment="study")
        assert cli("create", "--session", key, "--experiment", "study")["path"] == str(path)
        assert client.get(CLEAN + "?include_unclaimed=true").json() == []
    assert client.post(CLEAN, json=legacy_removal(plan)).status_code == 409
    assert path.exists()


def test_unclaimed_unknown_activity_requires_confirmation(legacy, monkeypatch):
    from scientist.workspace_activity import Activity

    client, path, _ = legacy
    monkeypatch.setattr("scientist.workspace_cleanup.local_activity", lambda: Activity())
    plan = legacy_plan(client)
    assert plan["activity"] == "unknown" and plan["token"]
    assert client.post(CLEAN, json=legacy_removal(plan)).is_success
    assert not path.exists()


def test_unclaimed_detached_reachable_and_unreachable(repo, legacy):
    client, path, tip = legacy
    run_git(path, "switch", "--detach", tip)
    assert legacy_plan(client)["token"]
    run_git(path, "commit", "--allow-empty", "-m", "private detached evidence")
    plan = legacy_plan(client)
    assert "reflog-only" in plan["blocked"] and "token" not in plan


def test_unclaimed_process_activity_parser(monkeypatch, tmp_path):
    import subprocess

    from scientist.workspace_activity import local_activity

    path = tmp_path / "work tree"
    other = tmp_path / "work tree other"
    data = b"p123\0\nn" + str(path / "source.py").encode() + b"\0\nn" + str(other).encode() + b"\0"
    monkeypatch.setattr("scientist.workspace_activity.os.access", lambda *_: True)
    monkeypatch.setattr(
        "scientist.workspace_activity.subprocess.run",
        lambda *_, **__: subprocess.CompletedProcess([], 0, data, b"warning"),
    )
    result = local_activity()
    assert result.status(path) == "in_use"
    assert result.status(other) == "in_use"
    assert result.status(tmp_path / "not used") == "unknown"


def test_managed_cleanup_protects_active_process(lab, monkeypatch):
    from scientist.workspace_activity import Activity

    client, key, path, _ = lab
    monkeypatch.setattr("scientist.workspace_cleanup.local_activity", lambda: Activity())
    assert close(client, key).is_success
    (plan,) = client.get(CLEAN).json()
    monkeypatch.setattr(
        "scientist.workspace_cleanup.local_activity",
        lambda: Activity(frozenset({path}), True),
    )
    assert client.post(CLEAN, json=removal(plan)).status_code == 409
    assert path.exists()


def test_unclaimed_protects_activity_detected_during_removal(legacy, monkeypatch):
    from scientist.workspace_activity import Activity

    client, path, _ = legacy
    plan = legacy_plan(client)
    scans = iter([Activity(complete=True), Activity(frozenset({path}), True)])
    monkeypatch.setattr("scientist.workspace_cleanup.local_activity", lambda: next(scans))
    assert client.post(CLEAN, json=legacy_removal(plan)).status_code == 409
    assert path.exists()


def test_real_local_process_detection(tmp_path):
    import os
    import subprocess
    import sys

    from scientist.workspace_activity import local_activity

    with subprocess.Popen(
        [sys.executable, "-c", "import time; print('ready', flush=True); time.sleep(30)"],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        env=os.environ.copy(),
    ) as child:
        try:
            assert child.stdout.readline() == b"ready\n"
            activity = local_activity()
            if activity.status(tmp_path) != "in_use" and not activity.complete:
                pytest.skip("System lsof unavailable or incomplete")
            assert activity.status(tmp_path) == "in_use"
        finally:
            child.terminate()


def test_unclaimed_cleanup_rejects_stale_branch_reservation(repo, legacy, cli):
    client, path, tip = legacy
    plan = legacy_plan(client)
    # The original candidate keeps its path, commit and Git registration.
    # Another session claims the branch while it is checked out elsewhere.
    run_git(path, "switch", "--detach", tip)
    key = session(client, experiment="study")
    owner = Path(cli("create", "--session", key, "--experiment", "study")["path"])
    run_git(owner, "switch", "--detach", tip)
    run_git(path, "switch", "experiments/study")
    blocked = legacy_plan(client)
    assert "reserved by another session" in blocked["blocked"]
    assert "token" not in blocked
    assert client.post(CLEAN, json=legacy_removal(plan)).status_code == 409
    assert path.exists() and owner.exists()
    assert close(client, key).is_success
    released = next(
        row
        for row in client.get(CLEAN + "?include_unclaimed=true").json()
        if row["path"] == str(path)
    )
    assert released["token"] == plan["token"]


def test_closed_managed_cleanup_rejects_stale_branch_reservation(repo, lab, cli):
    client, key, path, tip = lab
    assert close(client, key).is_success
    (plan,) = client.get(CLEAN).json()
    run_git(path, "switch", "--detach", tip)
    second = session(client, experiment="study")
    owner = Path(cli("create", "--session", second, "--experiment", "study")["path"])
    run_git(owner, "switch", "--detach", tip)
    run_git(path, "switch", "experiments/study")
    (blocked,) = client.get(CLEAN).json()
    assert "reserved by another session" in blocked["blocked"]
    assert "token" not in blocked
    assert client.post(CLEAN, json=removal(plan)).status_code == 409
    assert path.exists() and owner.exists()
