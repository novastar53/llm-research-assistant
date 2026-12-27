"""Exercise real Git history, including unrelated branches and shared commits."""

import json
from datetime import date

import pytest
from conftest import add_experiment, advance_branch, init_repo, manifest_dict, run_git
from fastapi.testclient import TestClient

from scientist.api import create_app
from scientist.errors import RefConflictError
from scientist.repository import ResearchRepository
from scientist.timeline import TimelineQuery, timeline


def events(repo, **query):
    return timeline(ResearchRepository(repo), TimelineQuery(**query))["events"]


def test_scope_requires_both_owning_manifest_and_branch_reachability(repo):
    base = add_experiment(repo, "base")
    shared = advance_branch(repo, "experiments/base", "experiment.md", "first")
    child = add_experiment(repo, "trial", base="experiments/base")
    # A commit on the child's branch briefly has the wrong experiment ID.
    advance_branch(repo, "experiments/trial", "experiment.json", json.dumps(manifest_dict("base")))
    fixed = advance_branch(
        repo, "experiments/trial", "experiment.json", json.dumps(manifest_dict("trial"))
    )
    (repo / "blog.md").write_text("uncommitted")
    rows = events(repo)
    assert {e["commit"]: e["experiment_id"] for e in rows} == {
        base: "base",
        shared: "base",
        child: "trial",
        fixed: "trial",
    }
    assert len(rows) == 4
    assert [e["commit"] for e in events(repo, experiments=["trial"])] == [fixed, child]
    assert [e["commit"] for e in events(repo, activity="journal")] == [shared]
    assert events(repo, experiments=[]) == []
    assert events(repo, activity="blog") == []
    assert run_git(repo, "status", "--porcelain") == "?? blog.md\n"


def test_merge_and_first_parent_changes(repo):
    base = add_experiment(repo, "study")
    run_git(repo, "checkout", "-qb", "side")
    side = advance_branch(repo, "side", "train.py", "x=1")
    main = advance_branch(repo, "experiments/study", "blog.md", "hello")
    run_git(repo, "merge", "-q", "--no-ff", "side", "-m", "bring in code")
    rows = events(repo)
    assert {r["commit"] for r in rows[1:]} == {base, main, side}
    assert rows[0]["activities"] == ["code", "merge"]
    assert rows[0]["changes"] == [{"path": "train.py", "status": "A", "readable": True}]
    assert events(repo, activity="merge") == rows[:1]


def test_manifest_repair_not_introduction_and_unsafe_paths(repo):
    first = add_experiment(repo, "study")
    advance_branch(repo, "experiments/study", "experiment.json", "broken")
    repaired = advance_branch(
        repo, "experiments/study", "experiment.json", json.dumps(manifest_dict("study"))
    )
    (repo / "results").mkdir()
    (repo / "results/one\ntwo.csv").write_text("hello")
    (repo / "results/link").symlink_to("experiment.json")
    (repo / ".env").write_text("ignored")
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-qm", "record results")
    run_git(repo, "rm", "-q", "results/one\ntwo.csv")
    run_git(repo, "commit", "-qm", "remove")
    removed, added, repair, start = events(repo)
    assert removed["changes"] == [
        {"path": "results/one\ntwo.csv", "status": "D", "readable": False}
    ]
    assert added["omitted"] == 1 and ".env" not in str(added)
    assert added["activities"] == ["results"]
    assert not added["changes"][0]["readable"]
    assert repair["commit"] == repaired and repair["activities"] == ["metadata"]
    assert start["commit"] == first and "introduced" in start["activities"]


def test_pages_cache_walk_and_reject_changed_scope_or_tips(repo, monkeypatch):
    add_experiment(repo, "one")
    for i in range(5):
        advance_branch(repo, "experiments/one", "experiment.md", str(i))
    research = ResearchRepository(repo)
    commands = []
    run = research._git.run

    def track(*args, **kwargs):
        commands.append(args[0])
        return run(*args, **kwargs)

    monkeypatch.setattr(research._git, "run", track)
    params = TimelineQuery(limit=2)
    cursor = None
    commits = []
    while True:
        page = timeline(research, params.model_copy(update={"cursor": cursor}))
        commits.extend(row["commit"] for row in page["events"])
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert commands.count("rev-list") == 1
    assert commits == run_git(repo, "rev-list", "HEAD").splitlines()[:-1]
    cursor = timeline(research, params)["next_cursor"]
    with pytest.raises(RefConflictError):
        timeline(research, TimelineQuery(cursor=cursor, activity="journal"))
    advance_branch(repo, "experiments/one", "blog.md", "new")
    with pytest.raises(RefConflictError):
        timeline(research, TimelineQuery(cursor=cursor))


def test_utc_dates_inclusive_and_skewed_clocks(repo, monkeypatch):
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-04-02T00:15:00+05:30")
    first = add_experiment(repo, "one")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-03-31T01:00:00Z")
    second = advance_branch(repo, "experiments/one", "references.md", "paper")
    day = date(2026, 4, 1)
    # The branch tip has an earlier timestamp than its parent.
    rows = events(repo)
    assert [(e["commit"], e["is_tip"]) for e in rows] == [(first, False), (second, True)]
    assert not events(repo, start=day, end=day)[0]["is_tip"]
    assert [e["commit"] for e in events(repo, start=day, end=day)] == [first]
    assert [e["commit"] for e in events(repo, activity="references")] == [second]


def test_sparse_activity_and_path_limits(repo, monkeypatch):
    add_experiment(repo, "one")
    (repo / "results").mkdir()
    (repo / "results/score.json").write_text("{}")
    advance_branch(repo, "experiments/one", "blog.md", "intro")
    run_git(repo, "add", "results")
    run_git(repo, "commit", "-qm", "results")
    advance_branch(repo, "experiments/one", "blog.md", "final")
    monkeypatch.setattr("scientist.timeline.BATCH", 1)
    monkeypatch.setattr("scientist.timeline.MAX_BATCHES", 1)
    monkeypatch.setattr("scientist.timeline.MAX_PATHS", 0)
    research = ResearchRepository(repo)
    page = timeline(research, TimelineQuery(activity="results"))
    assert page["events"] == [] and page["next_cursor"]
    older = timeline(research, TimelineQuery(activity="results", cursor=page["next_cursor"]))
    assert older["events"][0]["omitted"] == 1
    monkeypatch.setattr("scientist.timeline.MAX_HISTORY", 2)
    assert timeline(ResearchRepository(repo), TimelineQuery())["incomplete"]


def test_api_alias_validation_and_guard(repo, tmp_path):
    other = init_repo(tmp_path / "other")
    add_experiment(repo, "a")
    add_experiment(other, "b")
    with TestClient(create_app({"lab": repo, "second": other})) as client:
        url = "/api/timeline?repo=second"
        response = client.post(url, json={})
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["events"][0]["experiment_id"] == "b"
        assert client.post(url, json={"experiments": ["a"]}).status_code == 409
        assert client.post(url, json={"experiments": ["--all"]}).status_code == 422
        assert client.post(url, json={"cursor": "--all"}).status_code == 422
        assert client.post(url, json={"activity": "guess"}).status_code == 422
        assert client.post(url, json={"limit": 1000}).status_code == 422
        assert (
            client.post(url, json={"start": "2026-02-01", "end": "2025-01-01"}).status_code == 400
        )
        assert client.post(url, content="{}").status_code == 415
        assert (
            client.post(url, json={}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        )


def test_shallow_boundary_never_mistaken_for_an_introduction(repo, tmp_path):
    add_experiment(repo, "one")
    advance_branch(repo, "experiments/one", "blog.md", "first")
    advance_branch(repo, "experiments/one", "blog.md", "second")
    shallow = tmp_path / "shallow"
    run_git(repo, "clone", "--depth=2", "-b", "experiments/one", repo.as_uri(), str(shallow))
    research = ResearchRepository(shallow)
    result = timeline(research, TimelineQuery())
    assert result["incomplete"]
    first, boundary = result["events"]
    assert first["activities"] == ["blog"]
    assert boundary["activities"] == ["boundary"] and not boundary["changes"]
    cursor = timeline(research, TimelineQuery(limit=1))["next_cursor"]
    run_git(shallow, "fetch", "--unshallow")
    with pytest.raises(RefConflictError):
        timeline(research, TimelineQuery(cursor=cursor))
    assert not timeline(research, TimelineQuery())["incomplete"]


def test_empty_and_sha256_history_with_symlink_manifest(tmp_path):
    repo = init_repo(tmp_path / "sha256", object_format="sha256")
    assert events(repo) == []
    first = add_experiment(repo, "one")
    # Its link target is valid JSON text but Git mode must also be regular.
    (repo / "experiment.json").unlink()
    (repo / "experiment.json").symlink_to(json.dumps(manifest_dict("one")))
    run_git(repo, "add", "experiment.json")
    run_git(repo, "commit", "-qm", "not a regular manifest")
    (repo / "experiment.json").unlink()
    last = advance_branch(
        repo, "experiments/one", "experiment.json", json.dumps(manifest_dict("one"))
    )
    assert len(last) == 64
    assert [row["commit"] for row in events(repo)] == [last, first]
