"""Canonical branch inventory uses real Git and saved research session claims."""

from pathlib import Path

from conftest import add_experiment, run_git
from test_navigation import serve
from test_research_sessions import CREATE
from test_session_worktrees import session
from test_workspace_launch import workspace

from scientist.workspace_activity import Activity

URL = "/api/explorer/workspaces/branches"


def test_inventory_available_reserved_released_and_missing(repo, tmp_path, monkeypatch):
    add_experiment(repo, "study")
    add_experiment(repo, "future")
    run_git(repo, "switch", "main")
    path = tmp_path / "legacy"
    run_git(repo, "worktree", "add", str(path), "experiments/study")
    monkeypatch.setattr(
        "scientist.branch_workspaces.local_activity", lambda: Activity(complete=True)
    )
    monkeypatch.setattr("scientist.workspaces.local_activity", lambda: Activity(complete=True))
    with serve(repo) as (client, _):

        def rows():
            response = client.get(URL)
            response.raise_for_status()
            return {row["experiment"]: row for row in response.json()}

        assert rows()["study"]["state"] == "available"
        assert rows()["future"]["state"] == "not_created"
        assert rows()["study"]["paths"] == [str(path)]
        key = session(client, experiment="study")
        checkout = workspace(repo, "create", "--session", key, "--experiment", "study")
        assert Path(checkout["path"]) == path
        assert rows()["study"]["state"] == "reserved"
        assert rows()["study"]["session"]["id"] == key
        assert client.post(CREATE + "/close?session=" + key, json={}).is_success
        assert rows()["study"]["state"] == "available"
        (path / "draft").write_text("unfinished")
        assert rows()["study"]["state"] == "blocked"
        assert rows()["study"]["reason"] == "review tracked, untracked or ignored files"


def test_inventory_blocks_known_process_and_primary(repo, tmp_path, monkeypatch):
    add_experiment(repo, "study")
    add_experiment(repo, "primary")
    path = tmp_path / "legacy"
    run_git(repo, "worktree", "add", str(path), "experiments/study")
    monkeypatch.setattr(
        "scientist.branch_workspaces.local_activity", lambda: Activity(frozenset({path}), True)
    )
    with serve(repo) as (client, _):
        rows = {row["experiment"]: row for row in client.get(URL).json()}
        assert rows["study"]["state"] == "blocked" and rows["study"]["activity"] == "in_use"
        assert (
            rows["primary"]["state"] == "blocked"
            and rows["primary"]["reason"] == "primary checkout"
        )


def test_cli_branch_inventory(repo):
    add_experiment(repo, "study")
    run_git(repo, "switch", "main")
    (row,) = workspace(repo, "branches")
    assert row["experiment"] == "study"
    assert row["state"] == "not_created"


def test_claim_checks_local_process_before_reservation(repo, tmp_path, monkeypatch, capsys):
    from scientist.cli import main
    from scientist.session_store import SessionStore

    add_experiment(repo, "study")
    run_git(repo, "switch", "main")
    path = tmp_path / "occupied"
    run_git(repo, "worktree", "add", str(path), "experiments/study")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(
        "scientist.workspaces.local_activity", lambda: Activity(frozenset({path}), True)
    )
    with serve(repo) as (client, _):
        key = session(client, experiment="study")
        assert main(["workspace", "create", "--session", key, "--experiment", "study"]) == 1
        assert "local process" in capsys.readouterr().err
        assert SessionStore().read(key).existing_workspace is None


def test_reserved_inventory_blocks_local_activity(repo, monkeypatch):
    add_experiment(repo, "study")
    run_git(repo, "switch", "main")
    with serve(repo) as (client, _):
        key = session(client, experiment="study")
        checkout = workspace(repo, "create", "--session", key, "--experiment", "study")
        path = Path(checkout["path"])
        monkeypatch.setattr(
            "scientist.branch_workspaces.local_activity",
            lambda: Activity(frozenset({path}), True),
        )
        (row,) = client.get(URL).json()
        assert row["state"] == "blocked" and row["activity"] == "in_use"
        assert row["session"]["id"] == key
        monkeypatch.setattr(
            "scientist.branch_workspaces.local_activity", lambda: Activity(complete=True)
        )
        (row,) = client.get(URL).json()
        assert row["state"] == "reserved"
