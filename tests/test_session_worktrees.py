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
    return source, ("workspace", "migrate", "--experiment", "study")


def test_migrate_in_place_history_and_metadata(legacy, repo, cli):
    source, migrate = legacy
    (source / ".DS_Store").write_bytes(b"finder")
    (source / "__pycache__").mkdir()
    (source / "__pycache__/cache.pyc").write_bytes(b"cache")
    (repo / "README.md").write_text("local changes")
    before = cli("context")
    tip = run_git(source, "rev-parse", "HEAD").strip()
    plain = cli("workspace", "list")
    assert "migration" not in plain[1]
    report = cli("workspace", "list", "--audit")
    assert report[0]["migration"]["blocked"] == "primary checkout"
    check = report[1]["migration"]
    assert not check["blocked"]
    assert check["counts"]["metadata"] == check["counts"]["bytecode"] == 1
    cli("workspace", "create", "--experiment", "study", error="already checked out")
    preview = cli(*migrate)
    plan = preview["plan"]
    dest = Path(plan["destination"])
    assert plan["commit"] == tip and plan["source"] == str(source)
    assert not preview["moved"] and not dest.exists() and source.is_dir()
    assert cli("workspace", "list") == plain
    cli(*migrate, "--approve", "bad", error="approval mismatch")
    assert not dest.exists() and source.exists()
    moved = cli(*migrate, "--approve", preview["plan_sha256"])
    assert moved["moved"] and moved["previous_path"] == str(source)
    assert not source.exists() and moved["path"] == str(dest)
    assert not moved["detached"] and moved["branch"] == "experiments/study"
    assert (dest / ".DS_Store").read_bytes() == b"finder"
    assert (dest / "__pycache__/cache.pyc").read_bytes() == b"cache"
    assert cli("workspace", "inspect")["commit"] == tip
    assert not cli("workspace", "create", "--experiment", "study")["created"]
    assert cli("workspace", "list", "--audit")[1]["migration"]["blocked"] == "managed workspace"
    cli(*migrate, "--approve", preview["plan_sha256"], error="already exists")
    new = advance_branch(dest, "experiments/study", "results.md", "result")
    assert run_git(repo, "rev-parse", "experiments/study").strip() == new != tip
    assert (repo / "README.md").read_text() == "local changes" and cli("context") == before


def test_migration_rechecks_plan_and_blocks_local_files(legacy, repo, cli):
    source, migrate = legacy
    plan = cli(*migrate)["plan_sha256"]
    (source / ".DS_Store").touch()
    cli(*migrate, "--approve", plan, error="plan changed")
    plan = cli(*migrate)["plan_sha256"]
    advance_branch(source, "experiments/study", "journal", "update")
    cli(*migrate, "--approve", plan, error="plan changed")
    plan = cli(*migrate)["plan_sha256"]
    (repo / ".git/info/exclude").write_text("ignored-output/\n")
    (source / "ignored-output").mkdir()
    (source / "ignored-output/data").write_text("important")
    (source / "untracked\nnotes").write_text("untracked")
    (source / "README.md").write_text("staged")
    run_git(source, "add", "README.md")
    (source / "README.md").write_text("unstaged")
    check = cli("workspace", "list", "--audit")[1]["migration"]
    assert check["counts"]["ignored"] == 1
    assert check["counts"]["other_untracked"] == 1
    assert check["counts"]["tracked"] == 1
    cli(*migrate, "--approve", plan, error="review tracked")
    assert (source / "ignored-output/data").read_text() == "important"
    assert run_git(source, "show", ":README.md") == "staged"
    assert (source / "README.md").read_text() == "unstaged"


def test_migration_protects_existing_checkouts(legacy, repo, cli, monkeypatch):
    source, migrate = legacy
    plan = cli(*migrate)["plan_sha256"]
    with monkeypatch.context() as m:
        m.chdir(source)
        cli(*migrate, error="outside the source")
    run_git(repo, "worktree", "lock", str(source))
    cli(*migrate, "--approve", plan, error="locked")
    run_git(repo, "worktree", "unlock", str(source))
    with serve(source) as (client, _):
        session(client)
    cli(*migrate, "--approve", plan, error="saved session")
    assert source.is_dir()
    add_experiment(repo, "primary")
    cli("workspace", "migrate", "--experiment", "primary", error="primary checkout")


def test_migration_cannot_take_another_workspace(legacy, repo, cli):
    source, migrate = legacy
    with serve(repo) as (client, _):
        other = session(client)
    plan = cli(*migrate)["plan_sha256"]
    cli(*migrate, "--session", other, "--approve", plan, error="plan changed")
    assert source.exists()
    moved = cli(*migrate, "--approve", plan)
    cli(*migrate, "--session", other, error="managed workspace")
    assert Path(moved["path"]).is_dir()


def test_migration_keeps_detached_session_and_rejects_stale_owner(legacy, repo, cli, monkeypatch):
    source, migrate = legacy
    pin = run_git(source, "rev-parse", "HEAD").strip()
    snap = cli("workspace", "create", "--experiment", "study", "--revision", pin)
    note = Path(snap["path"]) / "workspace-test.txt"
    note.write_text("Hello from Agent 1")
    cli(*migrate, error="workspace already exists")
    with serve(repo) as (client, _):
        fresh = session(client, experiment="study")
    monkeypatch.setenv("SCIENTIST_SESSION", fresh)
    plan = cli(*migrate)["plan_sha256"]
    with monkeypatch.context() as m:
        m.setenv("SCIENTIST_OWNER_SESSION", fresh)
        m.setenv("SCIENTIST_ATTACHMENT_ID", "a" * 32)
        cli(*migrate, "--approve", plan, error="live agent attachment")
    assert source.exists()
    assert cli(*migrate, "--approve", plan)["moved"]
    assert note.read_text() == "Hello from Agent 1"
    assert cli("workspace", "inspect", "--session", snap["session_id"])["detached"]


def test_concurrent_migration_one_winner(legacy, repo, cli):
    source, migrate = legacy
    with serve(repo) as (client, _):
        keys = [os.environ["SCIENTIST_SESSION"], session(client)]
    plans = [cli(*migrate, "--session", key)["plan_sha256"] for key in keys]
    jobs = [
        subprocess.Popen(
            [
                sys.executable,
                "-m",
                "scientist.cli",
                *migrate,
                "--session",
                key,
                "--approve",
                digest,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        )
        for key, digest in zip(keys, plans, strict=True)
    ]
    results = [job.communicate(timeout=30) for job in jobs]
    assert sorted(job.returncode for job in jobs) == [0, 1], results
    assert sum("managed workspace" in err for _, err in results) == 1
    assert not source.exists()
    assert len(cli("workspace", "list")) == 2
