"""Exercise the on-demand panel and native revalidation against real local checkouts."""

import json
from pathlib import Path

import pytest
from conftest import add_experiment, advance_branch, init_repo, run_git
from test_navigation import serve
from test_research_sessions import CREATE
from test_session_worktrees import session

from scientist import workspace_status
from scientist.cli import main
from scientist.session_store import SessionStore

STATUS = "/api/explorer/workspaces"


def assert_unavailable(client, key, reason):
    for url in (STATUS, STATUS + "?session=" + key):
        item = client.get(url).json()[key]
        assert item["kind"] == "unknown" and item["dirty"] is None
        assert reason in item["warning"]
        assert "path" not in item and "token" not in item


def test_unclaimed_worktree_requires_the_saved_branch_and_commit(repo):
    pin = add_experiment(repo, "study")
    run_git(repo, "switch", "main")
    with serve(repo) as (client, _):
        key = session(client, experiment="study")
        store = SessionStore()
        path = store.root.parent.resolve() / "workspaces" / key
        run_git(repo, "worktree", "add", str(path), "experiments/study")
        valid = client.get(STATUS).json()[key]
        assert valid["kind"] == "managed" and valid["token"]
        # A sibling at the same commit still belongs to a different branch.
        run_git(path, "switch", "-c", "experiments/other")
        assert_unavailable(client, key, "unverified")
        run_git(path, "switch", "experiments/study")
        tip = advance_branch(path, "experiments/study", "journal", "newer")
        assert_unavailable(client, key, "unverified")
        run_git(path, "switch", "--detach", tip)
        assert_unavailable(client, key, "unverified")
        run_git(path, "switch", "--detach", pin)
        snapshot = client.get(STATUS + "?session=" + key).json()[key]
        assert snapshot["kind"] == "snapshot" and snapshot["commit"] == pin
        assert snapshot["token"] != valid["token"]
        run_git(repo, "branch", "-D", "experiments/study")
        assert_unavailable(client, key, "unverified")
        assert store.read(key).existing_workspace is None
        assert not (store.root / key / "workspace.json").exists()


def test_unclaimed_worktree_requires_unambiguous_selection(repo):
    one = add_experiment(repo, "one")
    two = add_experiment(repo, "two")
    with serve(repo) as (client, _):
        selected = [{"id": "one", "commit": one}, {"id": "two", "commit": two}]
        for key in (session(client), session(client, research={"experiments": selected})):
            path = SessionStore().root.parent.resolve() / "workspaces" / key
            run_git(repo, "worktree", "add", "--detach", str(path), one)
            assert_unavailable(client, key, "unverified")


def test_zero_exit_status_with_warning_is_unknown_for_all_sharing_sessions(repo, monkeypatch):
    # Simulate an unreadable untracked directory even on CI workers running as root.
    run = workspace_status.Git.run
    calls = 0

    def incomplete(git, *args, **kwargs):
        nonlocal calls
        result = run(git, *args, **kwargs)
        if "status" in args:
            assert result.returncode == 0
            calls += 1
            result.stderr = (
                b"warning: could not open directory 'private-data/': Permission denied\n"
            )
        return result

    with serve(repo) as (client, _):
        first, second = session(client), session(client)
        with monkeypatch.context() as patch:
            patch.setattr(workspace_status.Git, "run", incomplete)
            rows = client.get(STATUS).json()
            assert calls == 1
            for key in (first, second):
                assert rows[key]["dirty"] is None and "token" not in rows[key]
                assert "private-data" not in rows[key]["warning"]
            assert_unavailable(client, first, "Git status")
        assert client.get(STATUS).json()[first]["dirty"] is False


@pytest.fixture
def create(repo, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    for name in (
        "SCIENTIST_SESSION",
        "SCIENTIST_OWNER_SESSION",
        "SCIENTIST_ATTACHMENT_ID",
        "SCIENTIST_REPOS",
    ):
        monkeypatch.delenv(name, raising=False)

    def checkout(key, *options):
        assert (
            main(["workspace", "create", "--experiment", "study", "--session", key, *options]) == 0
        )
        return Path(json.loads(capsys.readouterr().out)["path"])

    return checkout


def test_panel_only_scans_on_demand_and_shares_repository_status(repo, monkeypatch):
    calls = []
    real = workspace_status._status

    def count(git, path, row):
        calls.append(path)
        return real(git, path, row)

    monkeypatch.setattr(workspace_status, "_status", count)
    with serve(repo) as (client, _):
        first, second = session(client), session(client)
        assert len(client.get(CREATE).json()) == 2 and not calls
        index = repo / ".git/index"
        before = index.stat().st_mtime_ns
        (repo / ".git/info/exclude").write_text("ignored\n")
        (repo / "ignored").write_text("local")
        result = client.get(STATUS)
        assert result.headers["cache-control"] == "no-store"
        assert calls == [repo.resolve()]
        data = result.json()
        assert data[first]["token"] != data[second]["token"]
        assert data[first]["kind"] == "repository"
        assert data[first]["branch"] == "main"
        assert data[first]["dirty"] is False
        (repo / "draft").write_text("local")
        assert client.get(STATUS).json()[second]["dirty"] is True
        assert len(calls) == 2
        assert index.stat().st_mtime_ns == before


@pytest.mark.parametrize("existing", [True, False])
def test_assigned_checkout_status_and_stale_links(repo, tmp_path, create, existing):
    tip = add_experiment(repo, "study")
    run_git(repo, "checkout", "main")
    if existing:
        run_git(repo, "worktree", "add", str(tmp_path / "legacy 雪"), "experiments/study")
    with serve(repo) as (client, _):
        key = session(client, experiment="study")
        path = create(key)
        before = run_git(repo, "worktree", "list", "--porcelain")
        current = client.get(STATUS).json()[key]
        assert current["kind"] == ("existing" if existing else "managed")
        assert current["branch"] == "experiments/study"
        assert current["path"] == str(path) and current["commit"] == tip
        assert current["dirty"] is False and len(current["token"]) == 64
        url = STATUS + "?session=" + key
        assert client.get(url).json() == {key: current}
        (path / "README.md").write_text("changed")
        assert client.get(url).json()[key]["dirty"] is True
        assert before == run_git(repo, "worktree", "list", "--porcelain")
        run_git(path, "add", "README.md")
        assert client.get(url).json()[key]["dirty"] is True
        run_git(path, "commit", "-m", "advance")
        updated = client.get(url).json()[key]
        assert updated["token"] != current["token"] and not updated["dirty"]
        run_git(path, "switch", "-c", "unrelated")
        changed = client.get(url).json()[key]
        assert "branch changed" in changed["warning"] and "token" not in changed
        path.rename(tmp_path / "moved")
        missing = client.get(STATUS).json()[key]
        assert "missing" in missing["warning"] and "path" not in missing


def test_snapshot_and_conflicting_claims(repo, create):
    pin = add_experiment(repo, "study")
    tip = advance_branch(repo, "experiments/study", "journal", "newer")
    with serve(repo) as (client, _):
        key = session(client, experiment="study", commit=pin)
        path = create(key, "--revision", pin)
        summary = client.get(STATUS).json()[key]
        assert summary["kind"] == "snapshot" and summary["branch"] is None
        assert summary["commit"] == pin and summary["dirty"] is False
        run_git(path, "switch", "--detach", tip)
        assert "changed commit" in client.get(STATUS).json()[key]["warning"]
        run_git(path, "switch", "--detach", pin)
        other = session(client)
        store = SessionStore()
        with store.locked():
            store.save_claim(other, store.read(key).existing_workspace)
        for item in client.get(STATUS).json().values():
            assert "another session" in item["warning"]
            assert item["dirty"] is None and "path" not in item and "token" not in item


def test_native_lookup_scopes_and_request_guards(repo, tmp_path):
    other = init_repo(tmp_path / "other")
    with serve({"lab": repo, "second": other}) as (client, _):
        key = client.post(CREATE + "?repo=second", json={"name": "Two"}).json()["id"]
        url = STATUS + "?session=" + key
        assert client.get(STATUS + "?repo=lab").json() == {}
        data = client.get(STATUS + "?repo=second").json()
        assert data[key]["alias"] == "second"
        assert client.get(url).json() == data
        assert client.get(url + "&repo=lab").is_error
        assert client.get(url + "&session=" + key).status_code == 400
        assert client.get(STATUS + "?session=../..").status_code == 400
        assert client.get(url, headers={"Origin": "https://example.org"}).status_code == 403
        assert client.get(url, headers={"Host": "example.org"}).status_code == 403
        assert client.post(CREATE + "/close?repo=second&session=" + key, json={}).is_success
        assert client.get(url).is_error


def test_concurrent_close_withholds_target_and_does_not_hold_session_lock(repo, monkeypatch):
    with serve(repo) as (client, _):
        key = session(client)
        real = workspace_status._status

        def closing(git, path, row):
            assert client.post(CREATE + "/close?session=" + key, json={}).is_success
            return real(git, path, row)

        monkeypatch.setattr(workspace_status, "_status", closing)
        result = client.get(STATUS).json()[key]
        assert "Session changed" in result["warning"] and "path" not in result


def test_damaged_lock_and_git_failure_never_look_clean(repo, monkeypatch):
    with serve(repo) as (client, _):
        key = session(client)
        second = session(client)
        (SessionStore().root / key / "agent.lock").mkdir()
        results = client.get(STATUS).json()
        assert "ownership" in results[key]["warning"] and "path" not in results[key]
        assert results[second]["dirty"] is False

        def fail(*args):
            raise OSError("private detail")

        monkeypatch.setattr(workspace_status, "_status", fail)
        result = client.get(STATUS).json()[second]
        assert result["dirty"] is None and "token" not in result
        assert "private detail" not in result["warning"]


def test_nested_repository_in_another_sessions_checkout_is_protected(repo, create):
    add_experiment(repo, "study")
    run_git(repo, "checkout", "main")
    with serve(repo) as (client, _):
        path = create(session(client, experiment="study"))
    nested = init_repo(path / "nested")
    with serve(nested) as (client, _):
        key = session(client)
        result = client.get(STATUS).json()[key]
        assert "another session" in result["warning"]
        assert "path" not in result and "token" not in result
