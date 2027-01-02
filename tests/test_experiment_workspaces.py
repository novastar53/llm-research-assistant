"""Opt-in child worktrees with real Git, an offline agent and live Explorer."""

# ruff: noqa: F811 -- pytest injects the imported CLI and launch fixtures.

import json
import sys
from pathlib import Path

import pytest
from conftest import add_experiment, advance_branch, init_repo, run_git
from test_navigation import serve
from test_research_sessions import CREATE, RESEARCH
from test_session_worktrees import cli, isolated  # noqa: F401
from test_workspace_launch import launch  # noqa: F401

from scientist import experiment_workspaces
from scientist.cli import main
from scientist.errors import GitError
from scientist.repository import ResearchRepository
from scientist.session_store import SessionStore


@pytest.fixture(autouse=True)
def root(repo, tmp_path, monkeypatch):
    monkeypatch.chdir(repo)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("SCIENTIST_WORKSPACE_MODE", raising=False)
    monkeypatch.delenv("SCIENTIST_WORKSPACE_CONFLICT", raising=False)


@pytest.fixture
def split(tmp_path):
    specs = tmp_path / "children.json"
    specs.write_text(json.dumps([{"id": x, "title": x} for x in ("left", "right")]))
    return ("split", "base", "--specs", str(specs), "--workspace")


def verify(row):
    name = row["manifest"]["id"]
    key = row["session_id"]
    checkout = row["workspace"]
    path = Path(checkout["path"])
    info = SessionStore().read(key)
    assert info.existing_workspace.path == str(path)
    assert info.research.focus == name and len(info.research.experiments) == 1
    assert info.research.experiments[0].commit == row["commit"]
    assert path.name == key == checkout["session_id"]
    assert checkout["storage"] == "session" and checkout["created"] and not checkout["dirty"]
    assert (
        run_git(path, "branch", "--show-current").strip() == row["branch"] == f"experiments/{name}"
    )
    assert run_git(path, "rev-parse", "HEAD").strip() == row["commit"] == checkout["commit"]
    return path


def test_opt_in_works_offline_and_round_trips_through_explorer(repo, cli):
    root = ("create", "base", "--base", "main", "--title", "Baseline")
    unchanged = cli(*root)
    assert set(unchanged) == {"branch", "manifest", "commit"}
    assert not SessionStore().root.exists()
    (repo / "README.md").write_text("staged")
    run_git(repo, "add", "README.md")
    (repo / "README.md").write_text("unstaged")
    (repo / "local").write_text("untracked")
    before = run_git(repo, "status", "--porcelain")
    row = cli("create", "new", "--base", "main", "--title", "New", "--tag", "pilot", "--workspace")
    path = verify(row)
    assert row["manifest"]["tags"] == ["pilot"] and not (path / "local").exists()
    key = row["session_id"]
    assert cli("workspace", "inspect", "--session", key)["path"] == str(path)
    with serve(repo) as (client, _):
        (saved,) = client.get(CREATE).json()
        assert saved["id"] == key and saved["ownership"]["state"] == "detached"
        assert client.post(CREATE + "/close?session=" + key, json={}).is_success
    assert cli("workspace", "cleanup", "--session", key)["removed"]
    assert not path.exists() and run_git(repo, "rev-parse", row["branch"]).strip() == row["commit"]
    assert run_git(repo, "status", "--porcelain") == before
    assert run_git(repo, "show", ":README.md") == "staged"
    assert (repo / "README.md").read_text() == "unstaged"


def test_split_pins_historical_parent_and_merge_inherits_one_tree(repo, split, cli):
    old = add_experiment(repo, "base")
    tip = advance_branch(repo, "experiments/base", "later", "new")
    rows = cli(*split, "--parent-commit", old)
    assert [r["manifest"]["id"] for r in rows] == ["left", "right"]
    left, right = map(verify, rows)
    assert left != right and not (left / "later").exists() and not (right / "later").exists()
    for row in rows:
        assert row["manifest"]["parents"] == [
            {"id": "base", "commit": old, "relationship": "split_from"}
        ]
    (left / "result").write_text("only left")
    run_git(left, "add", "result")
    run_git(left, "commit", "-m", "result")
    merged = cli(
        "merge",
        "left",
        "right",
        "--base-parent",
        "left",
        "--id",
        "joint",
        "--title",
        "Joint",
        "--workspace",
    )
    assert (verify(merged) / "result").read_text() == "only left"
    assert not (right / "result").exists()
    assert run_git(repo, "rev-parse", "HEAD").strip() == tip
    assert len(SessionStore().list()) == 3


def test_live_agent_can_prepare_child_without_changing_session(
    repo,
    tmp_path,
    cli,
    launch,
    monkeypatch,
):
    config = tmp_path / "aliases.toml"
    config.write_text(f'[repositories]\nlab = "{repo}"\n')
    monkeypatch.setenv("SCIENTIST_REPOS", str(config))
    parent = cli(
        "--repo", "@lab", "create", "base", "--base", "main", "--title", "B", "--workspace"
    )
    original = verify(parent)
    before = SessionStore().read(parent["session_id"])
    (original / "draft").write_text("keep")
    tools = tmp_path / "agent"
    tools.mkdir()
    agent = tools / "codex"
    agent.write_text(f"""#!{sys.executable}
import subprocess, sys
sys.exit(subprocess.call([sys.executable, "-m", "scientist.cli",
    "extend", "base", "child", "--title", "Child", "--workspace"]))
""")
    agent.chmod(0o700)
    row = launch(parent["session_id"], executable=agent)
    path = verify(row)
    assert path != original and not (path / "draft").exists()
    assert (original / "draft").read_text() == "keep"
    assert SessionStore().read(parent["session_id"]) == before
    assert SessionStore().read(row["session_id"]).alias == "lab"
    assert launch(row["session_id"])["path"] == str(path)
    with serve({"lab": repo}) as (client, _):
        assert {s["id"] for s in client.get(CREATE).json()} == {before.id, row["session_id"]}


@pytest.mark.parametrize(
    "reason", ["limit", "collision", "storage", "stale", "review", "wrong_repo"]
)
def test_preflight_does_not_publish_or_checkout(repo, split, cli, monkeypatch, tmp_path, reason):
    add_experiment(repo, "base")
    if reason == "limit":
        monkeypatch.setattr(experiment_workspaces, "MAX_SESSIONS", 1)
        error = "unused research sessions"
    elif reason == "collision":
        add_experiment(repo, "right")
        error = "already exists"
    elif reason == "storage":
        monkeypatch.setenv("XDG_STATE_HOME", str(repo / "state"))
        error = "outside existing"
    elif reason == "review":
        monkeypatch.setenv("SCIENTIST_WORKSPACE_MODE", "review")
        error = "Review mode"
    else:
        directory = init_repo(tmp_path / "other") if reason == "wrong_repo" else repo
        parent = cli(
            "--repo",
            str(directory),
            "create",
            "start",
            "--base",
            "main",
            "--title",
            "T",
            "--workspace",
        )
        monkeypatch.setenv("SCIENTIST_SESSION", parent["session_id"])
        if reason == "stale":
            monkeypatch.setenv("SCIENTIST_OWNER_SESSION", parent["session_id"])
            monkeypatch.setenv("SCIENTIST_ATTACHMENT_ID", "a" * 32)
            error = "live agent attachment"
        else:
            error = "session repository"
    sessions = SessionStore().list()
    refs = run_git(repo, "show-ref")
    trees = run_git(repo, "worktree", "list", "--porcelain")
    cli(*split, error=error)
    assert run_git(repo, "show-ref") == refs
    assert run_git(repo, "worktree", "list", "--porcelain") == trees
    assert SessionStore().list() == sessions


def test_partial_checkout_failure_preserves_branches_and_can_resume(
    repo,
    split,
    monkeypatch,
    capsys,
    cli,
):
    add_experiment(repo, "base")
    original = experiment_workspaces._add_checkout

    def fail(git, path, branch, commit):
        if branch == "experiments/left":
            raise GitError("checkout failed")
        return original(git, path, branch, commit)

    monkeypatch.setattr(experiment_workspaces, "_add_checkout", fail)
    assert main(list(split)) == 1
    out = capsys.readouterr()
    assert "Do not repeat" in out.err
    left, right = json.loads(out.out)
    assert left["workspace_error"] == "checkout failed" and "workspace" not in left
    other = verify(right)
    assert run_git(repo, "rev-parse", left["branch"]).strip() == left["commit"]
    ready = cli("workspace", "create", "--session", left["session_id"], "--experiment", "left")
    assert ready["commit"] == left["commit"] and other.is_dir()


def test_concurrent_advance_keeps_original_pin_and_refuses_checkout(repo, capsys, monkeypatch):
    publish = ResearchRepository._publish_new_refs

    def advance(self, refs):
        publish(self, refs)
        ref, oid = refs[0]
        later = run_git(repo, "commit-tree", oid + "^{tree}", "-p", oid, "-m", "later").strip()
        run_git(repo, "update-ref", ref, later, oid)

    monkeypatch.setattr(ResearchRepository, "_publish_new_refs", advance)
    assert main(["create", "base", "--base", "main", "--title", "Base", "--workspace"]) == 1
    row = json.loads(capsys.readouterr().out)
    assert "advanced" in row["workspace_error"] and "workspace" not in row
    pin = run_git(repo, "rev-parse", "experiments/base^").strip()
    item = SessionStore().read(row["session_id"])
    assert item.research.experiments[0].commit == row["commit"] == pin
    assert item.existing_workspace is None


def test_unborn_checkout_aborts_entire_split(repo, split, cli):
    add_experiment(repo, "base")
    run_git(repo, "switch", "--orphan", "experiments/left")
    before = run_git(repo, "show-ref")
    cli(*split, error="already exists in a Git checkout")
    assert run_git(repo, "show-ref") == before and not SessionStore().list()


def test_ambiguous_alias_requires_explicit_choice(repo, tmp_path, monkeypatch, cli):
    config = tmp_path / "repos.toml"
    config.write_text(f'[repositories]\nfirst = "{repo}"\nsecond = "{repo}"\n')
    monkeypatch.setenv("SCIENTIST_REPOS", str(config))
    args = ("create", "study", "--base", "main", "--title", "S", "--workspace")
    cli(*args, error="Multiple aliases")
    assert not SessionStore().list()
    row = cli("--repo", "@second", *args)
    verify(row)
    assert SessionStore().read(row["session_id"]).alias == "second"


def test_session_cannot_be_closed_during_checkout(repo, monkeypatch, cli):
    original = experiment_workspaces._add_checkout
    with serve(repo) as (client, _):

        def check(git, path, branch, commit):
            response = client.post(CREATE + "/close?session=" + path.name, json={})
            assert response.is_error and "in progress" in response.text
            return original(git, path, branch, commit)

        monkeypatch.setattr(experiment_workspaces, "_add_checkout", check)
        row = cli("create", "study", "--base", "main", "--title", "Study", "--workspace")
        verify(row)
        assert client.post(CREATE + "/close?session=" + row["session_id"], json={}).is_success


def test_linked_base_resolves_in_caller_and_child_binds_to_original(repo, cli, monkeypatch):
    parent = cli("create", "base", "--title", "Base", "--base", "main", "--workspace")
    path = verify(parent)
    monkeypatch.setenv("SCIENTIST_SESSION", parent["session_id"])
    monkeypatch.chdir(path)
    (path / "only-in-base").write_text("committed")
    run_git(path, "add", "only-in-base")
    run_git(path, "commit", "-m", "add code")
    (path / "only-in-base").write_text("local edits")
    for name, ref in [("current", "HEAD"), ("earlier", "HEAD^")]:
        expected = run_git(path, "rev-parse", ref).strip()
        row = cli("create", name, "--base", ref, "--title", name, "--workspace")
        child = verify(row)
        assert run_git(child, "rev-parse", "HEAD^").strip() == expected
        assert SessionStore().read(row["session_id"]).directory == str(repo.resolve())
        if ref == "HEAD":
            assert (child / "only-in-base").read_text() == "committed"
    assert (path / "only-in-base").read_text() == "local edits"
    assert run_git(repo, "branch", "--show-current").strip() == "main"


@pytest.mark.parametrize("change", ["switched", "locked"])
def test_changed_caller_rejected_before_publication(repo, cli, monkeypatch, change):
    parent = cli("create", "base", "--title", "Base", "--base", "main", "--workspace")
    path = verify(parent)
    if change == "switched":
        run_git(path, "switch", "-c", "other")
    else:
        run_git(repo, "worktree", "lock", str(path))
    monkeypatch.setenv("SCIENTIST_SESSION", parent["session_id"])
    monkeypatch.chdir(path)
    before = run_git(repo, "show-ref")
    cli("create", "trial", "--title", "Child", "--base", "HEAD", "--workspace", error="locked")
    assert run_git(repo, "show-ref") == before
    assert len(SessionStore().list()) == 1


@pytest.mark.parametrize("rename", ["source", "child"])
def test_rename_during_split_keeps_claim_and_cleanup(repo, cli, split, monkeypatch, rename):
    parent = cli("create", "base", "--title", "Base", "--base", "main", "--workspace")
    key = parent["session_id"]
    original = experiment_workspaces._add_checkout
    with serve(repo) as (client, _):

        def rename_after_checkout(git, path, branch, commit):
            current = original(git, path, branch, commit)
            if branch == "experiments/left":
                target = key if rename == "source" else path.name
                result = client.post(
                    CREATE + "/rename?session=" + target,
                    json={
                        "name": "New title",
                        "expected_update": SessionStore().read(target).updated,
                    },
                )
                result.raise_for_status()
            return current

        with monkeypatch.context() as m:
            m.setenv("SCIENTIST_SESSION", key)
            m.setattr(experiment_workspaces, "_add_checkout", rename_after_checkout)
            left, right = cli(*split)
        path = verify(left)
        verify(right)
        target = key if rename == "source" else left["session_id"]
        assert SessionStore().read(target).name == "New title"
        assert client.post(CREATE + "/close?session=" + left["session_id"], json={}).is_success
        assert cli("workspace", "cleanup", "--session", left["session_id"])["removed"]
        assert not path.exists()


@pytest.mark.parametrize("selector", ["path", "alias", "implicit"])
def test_workspace_visible_in_selected_explorer_mode(repo, tmp_path, monkeypatch, cli, selector):
    config = tmp_path / "repos.toml"
    config.write_text(f'[repositories]\nlab = "{repo}"\n')
    monkeypatch.setenv("SCIENTIST_REPOS", str(config))
    flags = {"path": ["--repo", str(repo)], "alias": ["--repo", "@lab"], "implicit": []}
    args = ("create", "trial", "--title", "Trial", "--base", "main", "--workspace")
    row = cli(*flags[selector], *args)
    verify(row)
    key = row["session_id"]
    with serve(repo if selector == "path" else {"lab": repo}) as (client, _):
        (saved,) = client.get(CREATE).json()
        assert saved["id"] == key and saved["alias"] == (None if selector == "path" else "lab")
        assert client.post(CREATE + "/close?session=" + key, json={}).is_success


def test_standalone_path_ignores_unavailable_alias_file(tmp_path, monkeypatch, cli):
    monkeypatch.setenv("SCIENTIST_REPOS", str(tmp_path / "missing.toml"))
    row = cli("--repo", ".", "create", "study", "--title", "Study", "--base", "main", "--workspace")
    verify(row)
    assert SessionStore().read(row["session_id"]).alias is None


@pytest.mark.parametrize("change", ["revision", "selection", "claim", "repository"])
def test_rename_tolerance_keeps_preflight_guards(repo, monkeypatch, cli, change):
    row = cli("create", "base", "--title", "Base", "--base", "main", "--workspace")
    key = row["session_id"]
    monkeypatch.setenv("SCIENTIST_SESSION", key)
    monkeypatch.chdir(verify(row))
    before = run_git(repo, "show-ref")
    original = experiment_workspaces._inspect_session

    def change_source(store, source, *args):
        checked = original(store, source, *args)
        with store.locked():
            current = store.read(key)
            current.name = "New title"
            if change == "revision":
                current.revision += 1
            elif change == "selection":
                current.research.focus = None
            elif change == "claim":
                current.existing_workspace.branch = "experiments/other"
                store.save_claim(key, current.existing_workspace)
            else:
                current.git_directory_id = (1, 2)
            store.save(current)
        return checked

    monkeypatch.setattr(experiment_workspaces, "_inspect_session", change_source)
    cli(
        "create",
        "child",
        "--title",
        "Child",
        "--base",
        "HEAD",
        "--workspace",
        error="Source session changed",
    )
    assert run_git(repo, "show-ref") == before
    assert len(SessionStore().list()) == 1


def test_selection_update_retries_after_checkout_without_losing_claim(repo, monkeypatch, cli):
    parent = cli("create", "base", "--title", "Base", "--base", "main", "--workspace")
    other = cli("create", "other", "--title", "Other", "--base", "main", "--workspace")
    key = parent["session_id"]
    original = experiment_workspaces._add_checkout
    with serve(repo) as (client, _):

        def update(session):
            return client.post(RESEARCH + session + "&revision=1", json={"experiments": []})

        def update_after_checkout(git, path, branch, commit):
            current = original(git, path, branch, commit)
            for session in (key, path.name):
                result = update(session)
                assert result.status_code == 400 and "in progress" in result.text
                assert SessionStore().read(session).revision == 1
            assert update(other["session_id"]).is_success
            return current

        with monkeypatch.context() as m:
            m.setenv("SCIENTIST_SESSION", key)
            m.setattr(experiment_workspaces, "_add_checkout", update_after_checkout)
            child = cli("extend", "base", "trial", "--title", "Trial", "--workspace")
        path = verify(child)
        for session in (key, child["session_id"]):
            assert update(session).json() == {"revision": 2}
        assert client.post(CREATE + "/close?session=" + child["session_id"], json={}).is_success
        assert cli("workspace", "cleanup", "--session", child["session_id"])["removed"]
        assert not path.exists()


def test_recreated_branch_cannot_create_second_reservation(repo, cli):
    args = ("create", "study", "--title", "Study", "--base", "main", "--workspace")
    row = cli(*args)
    path = Path(row["workspace"]["path"])
    run_git(path, "switch", "--detach")
    run_git(repo, "branch", "-D", "experiments/study")
    before = run_git(repo, "show-ref")
    cli(*args, error="reserved by another session")
    assert run_git(repo, "show-ref") == before
    assert [item.id for item in SessionStore().list()] == [row["session_id"]]
    assert path.exists()


def test_stale_reservation_aborts_entire_split(repo, split, cli):
    add_experiment(repo, "base")
    row = cli("create", "right", "--title", "Right", "--base", "main", "--workspace")
    run_git(Path(row["workspace"]["path"]), "switch", "--detach")
    run_git(repo, "branch", "-D", "experiments/right")
    before = run_git(repo, "show-ref")
    cli(*split, error="reserved by another session")
    assert run_git(repo, "show-ref") == before
    assert [item.id for item in SessionStore().list()] == [row["session_id"]]
