"""Real worktree checkouts, persisted sessions and a live Explorer."""

import json
import os
import select
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import add_experiment, advance_branch, init_repo, run_git
from test_navigation import serve
from test_research_sessions import CREATE

from scientist.cli import main
from scientist.session_store import SessionStore


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for key in (
        "SCIENTIST_SESSION",
        "SCIENTIST_OWNER_SESSION",
        "SCIENTIST_ATTACHMENT_ID",
        "SCIENTIST_REPOS",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path.resolve() / "state ' 雪"))


@pytest.fixture
def cli(capsys):
    def invoke(*args, error=None):
        status = main(list(args))
        output = capsys.readouterr()
        if error:
            assert status == 1 and error in output.err and not output.out, output
            return
        assert status == 0, output.err
        return json.loads(output.out)

    return invoke


def session(client, **data):
    response = client.post(CREATE, json={"name": "Study", **data})
    response.raise_for_status()
    return response.json()["id"]


def test_isolated_live_commits_and_session_close(diamond_repo, cli, monkeypatch):
    repo = diamond_repo
    monkeypatch.chdir(repo)
    with serve(repo) as (client, _):
        heads = client.get("/api/heads").json()
        selected = [{"id": key, "commit": heads[key]} for key in ("baseline", "double-q")]
        key = session(client, research={"experiments": selected, "focus": "baseline"})
        monkeypatch.setenv("SCIENTIST_SESSION", key)
        before = cli("context")
        (repo / "README.md").write_text("staged")
        run_git(repo, "add", "README.md")
        (repo / "README.md").write_text("local only")
        hook = repo / ".git/hooks/post-checkout"
        hook.write_text("#!/bin/sh\nexit 88\n")
        hook.chmod(0o755)
        cli("workspace", "inspect", error="no workspace")
        create = ("workspace", "create", "--experiment", "gaussian")
        row = cli(*create)
        path = Path(row["path"])
        assert row["created"] and not row["dirty"] and row["session_id"] == key
        assert row["branch"] == "experiments/gaussian" and row["commit"] == heads["gaussian"]
        hook.unlink()
        (path / "results.txt").write_text("new results")
        assert cli("workspace", "inspect")["dirty"]
        assert not cli(*create)["created"]
        assert client.get("/api/heads").json() == heads
        run_git(path, "add", "results.txt")
        run_git(path, "commit", "-m", "record results")
        new = run_git(path, "rev-parse", "HEAD").strip()
        assert client.get("/api/heads").json() == {**heads, "gaussian": new}
        assert cli("workspace", "inspect")["commit"] == new
        assert cli("context") == before
        assert run_git(repo, "branch", "--show-current").strip() == "main"
        assert run_git(repo, "show", ":README.md") == "staged"
        assert (repo / "README.md").read_text() == "local only"
        assert not (repo / "results.txt").exists()
        (path / "draft").write_text("unsaved")
        assert client.post(CREATE + "/close?session=" + key, json={}).is_success
        assert (path / "draft").read_text() == "unsaved"
        assert cli("workspace", "list")[1]["path"] == str(path)
        cli("workspace", "inspect", error="closed")


def test_historical_checkout_and_guards(repo, cli, tmp_path):
    pin = add_experiment(repo, "study")
    tip = advance_branch(repo, "experiments/study", "journal", "later")
    with serve(repo) as (client, _):
        key = session(client, experiment="study", commit=pin)
    create = ("workspace", "create", "--session", key, "--experiment", "study")
    cli(*create, error="already checked out")
    for bad in ("HEAD", pin[:8], "0" * 40, "../main"):
        cli(*create, "--revision", bad, error="error [")
    row = cli(*create, "--revision", pin)
    assert row["detached"] and row["branch"] is None and row["commit"] == pin
    path = Path(row["path"])
    assert not (path / "journal").exists()
    (path / "notes").write_text("preserve")
    cli(*create, "--revision", tip, error="different workspace")
    cli(*create, error="different workspace")
    assert (path / "notes").read_text() == "preserve"
    assert run_git(repo, "rev-parse", "HEAD").strip() == tip
    # Discovery also shows ordinary Git worktrees without assigning a session.
    extra = tmp_path / "ordinary worktree"
    run_git(repo, "worktree", "add", "--detach", str(extra), tip)
    run_git(repo, "worktree", "lock", "--reason", "keep", str(extra))
    rows = cli("--repo", str(path), "workspace", "list")
    ordinary = next(r for r in rows if r["path"] == str(extra.resolve()))
    assert ordinary["locked"] and ordinary["session_id"] is None
    assert rows[0]["primary"] and rows[0]["path"] == str(repo.resolve())
    assert all("dirty" not in row for row in rows)


def test_bindings_and_storage(repo, tmp_path, cli, monkeypatch):
    add_experiment(repo, "study")
    run_git(repo, "checkout", "main")
    other = init_repo(tmp_path / "other")
    config = tmp_path / "lab.toml"
    with serve({"lab": repo}) as (client, _):
        key = client.post(CREATE + "?repo=lab", json={"name": "Bound"}).json()["id"]
    create = ("--repos", str(config), "workspace", "create", "--experiment", "study")
    cli(*create, error="specify --session")
    monkeypatch.setenv("SCIENTIST_SESSION", key)
    monkeypatch.setenv("SCIENTIST_OWNER_SESSION", key)
    cli(*create, "--session", "b" * 32, error="different research session")
    monkeypatch.delenv("SCIENTIST_OWNER_SESSION")
    cli("--repo", str(other), *create, error="already identifies")
    config.write_text(f'[repositories]\nlab="{other}"\n')
    cli(*create, error="no longer matches")
    config.write_text(f'[repositories]\nlab="{repo}"\n')
    root = SessionStore().root.parent / "workspaces"
    root.symlink_to(other)
    cli(*create, error="symlink")
    root.unlink()
    root.mkdir()
    path = root / key
    path.symlink_to(other)
    cli(*create, error="already exists")
    path.unlink()
    path.mkdir()
    cli(*create, error="already exists")
    path.rmdir()
    with monkeypatch.context() as m:
        m.setenv("GIT_INDEX_FILE", str(repo / ".git/index"))
        cli(*create, error="overrides")
    assert cli(*create)["created"]
    shutil.rmtree(path)
    cli(*create, error="missing or invalid")
    assert not path.exists()


def test_concurrent_creation(repo, cli):
    add_experiment(repo, "study")
    run_git(repo, "checkout", "main")
    with serve(repo) as (client, _):
        keys = [session(client), session(client)]
        store = SessionStore()
        with store.workspace_guard(keys[0]):
            assert client.post(CREATE + "/close?session=" + keys[0], json={}).is_error
            assert store.read(keys[0])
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
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
            )
            for key in keys
        ]
        results = [job.communicate(timeout=30) for job in jobs]
        assert sorted(job.returncode for job in jobs) == [0, 1], results
        assert sum("already checked out" in err for _, err in results) == 1
        assert len(cli("--repo", str(repo), "workspace", "list")) == 2


def test_multiple_workspaces_linked_origin_and_relative_links(repo, tmp_path, cli):
    first = add_experiment(repo, "first")
    second = add_experiment(repo, "second")
    run_git(repo, "checkout", "main")
    linked = tmp_path / "starting point"
    run_git(repo, "worktree", "add", "--detach", str(linked), first)
    run_git(repo, "config", "worktree.useRelativePaths", "true")
    with serve(linked) as (client, _):
        a, b = session(client), session(client)
    paths = []
    for key, target, commit in ((a, "first", first), (b, "second", second)):
        row = cli("workspace", "create", "--experiment", target, "--session", key)
        assert row["commit"] == commit
        paths.append(Path(row["path"]))
    assert paths[0] != paths[1]
    # Redirecting .git to a sibling in the same repository must not work.
    (paths[0] / ".git").write_bytes((paths[1] / ".git").read_bytes())
    cli("workspace", "inspect", "--session", a, error="registration")
    assert cli("workspace", "inspect", "--session", b)["commit"] == second


def test_workspace_storage_cannot_be_under_primary(repo, monkeypatch, cli):
    add_experiment(repo, "study")
    run_git(repo, "checkout", "main")
    monkeypatch.setenv("XDG_STATE_HOME", str(repo / "state"))
    with serve(repo) as (client, _):
        key = session(client)
    cli("workspace", "create", "--session", key, "--experiment", "study", error="outside existing")
    assert not (SessionStore().root.parent / "workspaces").exists()


def test_handoff_requires_current_live_attachment(repo, cli, monkeypatch, tmp_path):
    add_experiment(repo, "study")
    run_git(repo, "checkout", "main")
    with serve(repo) as (client, _):
        key = session(client)
        agent = tmp_path / "codex"
        agent.write_text('#!/bin/sh\necho "$SCIENTIST_ATTACHMENT_ID"\nread -r done\n')
        agent.chmod(0o755)
        launch = [
            sys.executable,
            "-m",
            "scientist.cli",
            "session",
            "attach",
            key,
            "--agent",
            str(agent),
        ]
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
        first = subprocess.run(
            launch,
            cwd=repo,
            env=env,
            input="done\n",
            text=True,
            capture_output=True,
            check=True,
            timeout=15,
        )
        old = first.stdout.strip()
        assert old
        # A background worker inherits the first agent's environment after it exits.
        monkeypatch.setenv("SCIENTIST_SESSION", key)
        monkeypatch.setenv("SCIENTIST_OWNER_SESSION", key)
        monkeypatch.setenv("SCIENTIST_ATTACHMENT_ID", old)
        create = ("workspace", "create", "--experiment", "study")
        cli(*create, error="live agent attachment")
        with subprocess.Popen(
            launch, cwd=repo, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        ) as second:
            try:
                assert select.select([second.stdout], [], [], 15)[0]
                current = second.stdout.readline().strip()
                assert current and current != old
                assert client.get(CREATE).json()[0]["ownership"] == {
                    "agent": "codex",
                    "state": "attached",
                }
                cli(*create, error="live agent attachment")
                monkeypatch.delenv("SCIENTIST_ATTACHMENT_ID")
                cli(*create, error="live agent attachment")
                with monkeypatch.context() as m:
                    m.delenv("SCIENTIST_OWNER_SESSION")
                    cli(*create, error="agent is attached")
                assert len(cli("--repo", str(repo), "workspace", "list")) == 1
                monkeypatch.setenv("SCIENTIST_ATTACHMENT_ID", current)
                assert cli(*create)["created"]
                assert not cli(*create)["created"]
            finally:
                second.kill()


def test_interrupted_checkout_preserved_until_recovery(repo, cli, monkeypatch):
    add_experiment(repo, "study")
    run_git(repo, "checkout", "main")
    with serve(repo) as (client, _):
        key = session(client)
    monkeypatch.setenv("SCIENTIST_SESSION", key)
    path = SessionStore().root.parent / "workspaces" / key
    # Reproduce Git's registration and partial files after an interrupted add.
    run_git(
        repo,
        "worktree",
        "add",
        "--no-checkout",
        "--lock",
        "--reason",
        "initializing",
        str(path),
        "experiments/study",
    )
    (path / "notes").write_text("keep this")
    row = cli("--repo", str(repo), "workspace", "list")[1]
    assert row["initializing"] and row["locked"]
    create = ("workspace", "create", "--experiment", "study")
    cli(*create, error="initializing")
    cli("workspace", "inspect", error="initializing")
    assert (path / "notes").read_text() == "keep this"
    assert not (path / "experiment.json").exists()
    assert "locked initializing" in run_git(repo, "worktree", "list", "--porcelain")
    # A deliberate retention lock is different from an incomplete checkout.
    run_git(repo, "worktree", "unlock", str(path))
    cli(*create, error="missing Git index")
    run_git(path, "restore", "--source=HEAD", "--staged", "--worktree", ".")
    run_git(repo, "worktree", "lock", "--reason", "retain", str(path))
    row = cli(*create)
    assert row["dirty"] and row["locked"] and not row["created"] and not row["initializing"]


def test_replacement_at_same_path_is_rejected_even_without_selection(repo, tmp_path, cli):
    add_experiment(repo, "study")
    run_git(repo, "checkout", "main")
    with serve(repo) as (client, _):
        empty = session(client)
        pinned = session(client, experiment="study")
    original = repo.rename(tmp_path / "original")
    shutil.copytree(original, repo)
    for key in (empty, pinned):
        cli("workspace", "inspect", "--session", key, error="saved Git directory changed")
        cli(
            "workspace",
            "create",
            "--experiment",
            "study",
            "--session",
            key,
            error="saved Git directory changed",
        )
    assert len(cli("--repo", str(repo), "workspace", "list")) == 1


def test_revalidate_saved_evidence_for_new_and_legacy_sessions(repo, cli):
    add_experiment(repo, "source")
    add_experiment(repo, "study")
    run_git(repo, "checkout", "main")
    with serve(repo) as (client, _):
        current = session(client, experiment="source")
        legacy = session(client, experiment="source")
        empty = session(client)
    for key in (legacy, empty):
        record = SessionStore().root / key / "context.json"
        data = json.loads(record.read_text())
        del data["git_directory_id"]
        record.write_text(json.dumps(data))
    create = ("workspace", "create", "--experiment", "study", "--session")
    cli(*create, empty, error="older session")
    assert cli(*create, legacy)["created"]
    run_git(repo, "branch", "-D", "experiments/source")
    for key in (current, legacy):
        cli(*create, key, error="source")
    assert cli("workspace", "inspect", "--session", legacy)["branch"] == "experiments/study"


@pytest.fixture
def legacy(repo, tmp_path, monkeypatch):
    add_experiment(repo, "study")
    run_git(repo, "checkout", "main")
    source = tmp_path.resolve() / "old checkout ' 雪"
    run_git(repo, "worktree", "add", str(source), "experiments/study")
    with serve(repo) as (client, _):
        key = session(client, experiment="study")
    monkeypatch.chdir(repo)
    monkeypatch.setenv("SCIENTIST_SESSION", key)
    return source, ("workspace", "create", "--experiment", "study")


def test_reuse_keeps_paths_history_and_metadata(legacy, repo, cli):
    source, create = legacy
    (source / ".DS_Store").write_bytes(b"finder")
    (source / "__pycache__").mkdir()
    (source / "__pycache__/cache.pyc").write_bytes(b"cache")
    (repo / "README.md").write_text("local changes")
    before = cli("context")
    inventory = run_git(repo, "worktree", "list", "--porcelain")
    tip = run_git(source, "rev-parse", "HEAD").strip()
    assert "reuse" not in cli("workspace", "list")[1]
    report = cli("workspace", "list", "--audit")
    assert report[0]["reuse"]["blocked"] == "primary checkout"
    check = report[1]["reuse"]
    assert not check["blocked"]
    assert check["counts"]["metadata"] == check["counts"]["bytecode"] == 1
    assert not cli("workspace", "list")[1]["session_id"]
    claimed = cli(*create)
    assert claimed["storage"] == "existing" and not claimed["created"]
    assert claimed["path"] == str(source) and claimed["commit"] == tip
    assert not claimed["detached"] and claimed["branch"] == "experiments/study"
    assert run_git(repo, "worktree", "list", "--porcelain") == inventory
    assert not (SessionStore().root.parent / "workspaces").exists()
    assert (source / ".DS_Store").read_bytes() == b"finder"
    assert (source / "__pycache__/cache.pyc").read_bytes() == b"cache"
    assert cli("workspace", "inspect")["commit"] == tip
    assert cli("workspace", "list")[1]["session_id"] == before["id"]
    (source / "draft").write_text("uncommitted")
    assert cli(*create)["dirty"]
    cli(*create, "--revision", tip, error="different workspace")
    new = advance_branch(source, "experiments/study", "results.md", "result")
    assert cli(*create)["commit"] == new != tip
    assert (repo / "README.md").read_text() == "local changes" and cli("context") == before


def test_claim_blocks_local_work(legacy, repo, cli):
    source, create = legacy
    (repo / ".git/info/exclude").write_text("ignored-output/\n")
    (source / "ignored-output").mkdir()
    (source / "ignored-output/data").write_text("important")
    cli(*create, error="review tracked")
    (source / "untracked\nnotes").write_text("untracked")
    (source / "README.md").write_text("staged")
    run_git(source, "add", "README.md")
    (source / "README.md").write_text("unstaged")
    check = cli("workspace", "list", "--audit")[1]["reuse"]
    assert check["counts"]["ignored"] == 1
    assert check["counts"]["other_untracked"] == 1
    assert check["counts"]["tracked"] == 1
    cli(*create, error="review tracked")
    assert (source / "ignored-output/data").read_text() == "important"
    assert run_git(source, "show", ":README.md") == "staged"
    assert (source / "README.md").read_text() == "unstaged"


def test_claim_protects_other_checkouts(legacy, repo, cli):
    source, create = legacy
    run_git(repo, "worktree", "lock", str(source))
    cli(*create, error="locked")
    run_git(repo, "worktree", "unlock", str(source))
    with serve(source) as (client, _):
        session(client)
    cli(*create, error="saved session")
    add_experiment(repo, "primary")
    cli("workspace", "create", "--experiment", "primary", error="primary checkout")


def test_claim_keeps_detached_workspace_and_rejects_stale_owner(legacy, repo, cli, monkeypatch):
    source, create = legacy
    pin = run_git(source, "rev-parse", "HEAD").strip()
    snap = cli(*create, "--revision", pin)
    assert snap["storage"] == "session"
    note = Path(snap["path"]) / "workspace-test.txt"
    note.write_text("Hello from Agent 1")
    cli(*create, error="different workspace")
    with serve(repo) as (client, _):
        fresh = session(client, experiment="study")
    monkeypatch.setenv("SCIENTIST_SESSION", fresh)
    with monkeypatch.context() as m:
        m.setenv("SCIENTIST_OWNER_SESSION", fresh)
        m.setenv("SCIENTIST_ATTACHMENT_ID", "a" * 32)
        cli(*create, error="live agent attachment")
    assert cli(*create)["path"] == str(source)
    assert note.read_text() == "Hello from Agent 1"
    assert cli("workspace", "inspect", "--session", snap["session_id"])["detached"]


def test_concurrent_claim_release_and_reclaim(legacy, repo, cli):
    source, create = legacy
    with serve(repo) as (client, _):
        keys = [os.environ["SCIENTIST_SESSION"], session(client)]
    jobs = [
        subprocess.Popen(
            [sys.executable, "-m", "scientist.cli", *create, "--session", key],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        )
        for key in keys
    ]
    results = [job.communicate(timeout=30) for job in jobs]
    assert sorted(job.returncode for job in jobs) == [0, 1], results
    assert sum("claimed by another session" in err for _, err in results) == 1
    winner = next(json.loads(out)["session_id"] for out, err in results if out)
    loser = next(key for key in keys if key != winner)
    with serve(repo) as (client, _):
        cli(*create, "--session", loser, error="claimed by another session")
        unrelated = SessionStore().root / winner / ".DS_Store"
        unrelated.write_bytes(b"finder")
        assert client.post(CREATE + "/close?session=" + winner, json={}).is_success
        assert unrelated.read_bytes() == b"finder"
        assert not cli("workspace", "list")[1]["session_id"]
        assert cli(*create, "--session", loser)["path"] == str(source)
        assert len(cli("workspace", "list")) == 2
        (source / "draft").write_text("keep")
        assert client.post(CREATE + "/close?session=" + loser, json={}).is_success
        assert (source / "draft").read_text() == "keep"
        cli(*create, "--session", session(client), error="review tracked")


def test_stale_claim_does_not_create_replacement(legacy, repo, cli, tmp_path):
    source, create = legacy
    cli(*create)
    run_git(source, "switch", "--detach")
    cli(*create, error="changed branch")
    cli("workspace", "inspect", error="changed branch")
    run_git(source, "switch", "experiments/study")
    run_git(repo, "worktree", "move", str(source), str(tmp_path / "renamed"))
    cli(*create, error="missing or moved")
    with serve(repo) as (client, _):
        cli(*create, "--session", session(client), error="claimed by another session")
    assert not (SessionStore().root.parent / "workspaces").exists()
    for audit in (False, True):
        row = cli("workspace", "list", *(["--audit"] if audit else []))[1]
        assert row["session_id"] == os.environ["SCIENTIST_SESSION"]
        assert row["storage"] == "existing"
        if audit:
            assert "moved" in row["reuse"]["blocked"]


@pytest.mark.parametrize("filename", ["context.json", "workspace.json", "missing-context"])
def test_unreadable_record_cannot_free_checkout(legacy, repo, cli, filename):
    source, create = legacy
    owner = cli(*create)["session_id"]
    with serve(repo) as (client, _):
        second = session(client)
    store = SessionStore()
    missing = filename == "missing-context"
    record = store.root / owner / ("context.json" if missing else filename)
    original = record.read_bytes()
    if missing:
        record.unlink()
    else:
        record.write_bytes(b"{")
    assert [s.id for s in store.list()] == [second]
    cli(*create, "--session", second, error="cannot verify workspace ownership")
    cli("workspace", "list", "--audit", error="cannot verify workspace ownership")
    record.write_bytes(original)
    assert cli("workspace", "inspect")["path"] == str(source)
    assert store.read(second).existing_workspace is None
    cli(*create, "--session", second, error="claimed by another session")


def test_conflicting_claims_are_not_valid_owners(legacy, repo, cli):
    _, create = legacy
    owner = cli(*create)["session_id"]
    with serve(repo) as (client, _):
        second = session(client)
    root = SessionStore().root
    shutil.copy(root / owner / "workspace.json", root / second / "workspace.json")
    for key in (owner, second):
        cli("workspace", "inspect", "--session", key, error="conflicting workspace claims")
        cli(*create, "--session", key, error="conflicting workspace claims")
    cli("workspace", "list", "--audit", error="conflicting workspace claims")


@pytest.mark.parametrize("change", ["README.md", "draft", "ignored", "lock", ".DS_Store"])
def test_claim_rechecks_local_changes(legacy, repo, cli, monkeypatch, change):
    from scientist import workspaces

    source, create = legacy
    (repo / ".git/info/exclude").write_text("ignored\n")
    assess = workspaces._assess

    def interleave(*args, **kwargs):
        result = assess(*args, **kwargs)
        if not result["blocked"]:
            if change == "lock":
                run_git(repo, "worktree", "lock", str(source))
            else:
                (source / change).write_text("in progress")
        return result

    monkeypatch.setattr(workspaces, "_assess", interleave)
    if change == ".DS_Store":
        assert cli(*create)["dirty"]
    else:
        cli(*create, error="locked" if change == "lock" else "review tracked")
        assert SessionStore().read(os.environ["SCIENTIST_SESSION"]).existing_workspace is None
    if change != "lock":
        assert (source / change).read_text() == "in progress"


def test_claim_keeps_phase_one_context_readable(legacy, cli):
    source, create = legacy
    store = SessionStore()
    key = os.environ["SCIENTIST_SESSION"]
    record = store.root / key / "context.json"
    before = record.read_bytes()
    assert "existing_workspace" not in json.loads(before)
    cli(*create)
    assert record.read_bytes() == before
    # Upgrade an inline pre-release record during a normal metadata edit.
    data = json.loads(before)
    claim = record.with_name("workspace.json")
    data["existing_workspace"] = json.loads(claim.read_bytes())
    record.write_text(json.dumps(data))
    claim.unlink()
    with store.locked():
        item = store.read(key)
        item.name = "Renamed"
        store.save(item)
    assert "existing_workspace" not in json.loads(record.read_bytes())
    assert cli("workspace", "inspect")["path"] == str(source)


def test_agent_launch_blocks_checkout_claimed_elsewhere(legacy, repo, cli, tmp_path):
    source, create = legacy
    owner = cli(*create)["session_id"]
    with serve(source) as (client, _):
        second = session(client)
    agent = tmp_path / "codex"
    agent.write_text('#!/bin/sh\necho "${SCIENTIST_WORKSPACE_CONFLICT:-unset}"\n')
    agent.chmod(0o755)
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(sys.path),
        "SCIENTIST_WORKSPACE_CONFLICT": "stale",
    }
    env.pop("SCIENTIST_SESSION")

    def launch(directory, key):
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "scientist.cli",
                "session",
                "attach",
                key,
                "--agent",
                str(agent),
            ],
            cwd=directory,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

    blocked = launch(source, second)
    assert blocked.returncode == 1 and "experiment branch" in blocked.stderr
    assert not blocked.stdout
    clean = launch(repo, owner)
    assert clean.returncode == 0 and "Workspace:" in clean.stderr
    assert clean.stdout.strip() == "unset"
