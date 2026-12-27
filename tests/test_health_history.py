"""Phase 2 uses the captured experiment history, independent of checkout and clocks."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from conftest import add_experiment, advance_branch, parent_ref, run_git
from fastapi.testclient import TestClient
from test_audit import commit, record

from scientist import monitor
from scientist.api import create_app
from scientist.audit import audit
from scientist.cli import main
from scientist.errors import InvalidArgumentError
from scientist.repository import ResearchRepository
from scientist.runner import RunnerError


def result(repo, name="trial/summary.json"):
    path = repo / "results" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("evidence")
    return commit(repo)


def findings(research, **options):
    return {f["code"]: f for f in audit(research, **options)["findings"]}


def test_commit_order_and_independent_document_edits(repo, monkeypatch):
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2020-05-20T12:00:00Z")
    record(repo)
    pin = result(repo)
    research = ResearchRepository(repo)
    first = findings(research, alias="lab")
    assert set(first) == {"journal_behind", "blog_behind"}
    assert first["journal_behind"]["evidence_commit"] == pin
    assert first["blog_behind"]["url"] == f"/repos/lab/experiments/study?commit={pin}&file=blog.md"
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2019-01-01T12:00:00Z")
    journal = advance_branch(repo, "experiments/study", "experiment.md", "new")
    (repo / "blog.md").write_text("uncommitted edit")
    second = findings(research)
    assert set(second) == {"blog_behind"}
    assert second["blog_behind"]["commit"] == journal
    assert second["blog_behind"]["evidence_commit"] == pin
    commit(repo)
    assert findings(research) == {}
    (repo / "blog.md").write_text("new")
    result(repo, "figure.svg")
    assert set(findings(research)) == {"journal_behind"}


def test_deletions_placeholders_and_mode_changes_are_not_new_results(repo):
    record(repo)
    result(repo)
    (repo / "blog.md").write_text("later")
    (repo / "experiment.md").write_text("later")
    commit(repo)
    (repo / "results/trial/summary.json").chmod(0o755)
    (repo / "results/alias").symlink_to("../blog.md")
    (repo / "results/empty").touch()
    result(repo, ".gitkeep")
    result(repo, ".env")
    research = ResearchRepository(repo)
    assert findings(research) == {}
    result(repo, "temporary")
    assert len(findings(research)) == 2
    (repo / "results/temporary").unlink()
    commit(repo)
    assert findings(research) == {}


def test_inherited_results_and_changes_to_multiple_pinned_parents(repo):
    record(repo, "one")
    pin = result(repo)
    record(repo, "two")
    add_experiment(
        repo,
        "child",
        parents=[parent_ref(repo, "one"), parent_ref(repo, "two")],
        base="experiments/one",
    )
    research = ResearchRepository(repo)

    def child_rows():
        return [row for row in audit(research)["findings"] if row["experiment_id"] == "child"]

    assert not child_rows()
    updated = advance_branch(repo, "experiments/one", "notes", "later")
    advance_branch(repo, "experiments/two", "notes", "later")
    rows = child_rows()
    assert {row["parent_id"] for row in rows} == {"one", "two"}
    assert all(row["code"] == "parent_advanced" and row["severity"] == "info" for row in rows)
    assert rows[0]["parent_pin"] == pin
    assert rows[0]["evidence_commit"] == updated
    run_git(repo, "checkout", "-q", "experiments/child")
    result(repo, "fresh")
    assert {f["code"] for f in child_rows()} == {"parent_advanced", "journal_behind", "blog_behind"}


def test_first_parent_merge_and_history_limits(repo, monkeypatch):
    record(repo)
    run_git(repo, "checkout", "-qb", "side")
    result(repo)
    advance_branch(repo, "experiments/study", "experiment.md", "main")
    run_git(repo, "merge", "-q", "--no-ff", "side", "-m", "include results")
    merge = run_git(repo, "rev-parse", "HEAD").strip()
    assert {f["evidence_commit"] for f in findings(ResearchRepository(repo)).values()} == {merge}
    advance_branch(repo, "experiments/study", "unrelated", "other")
    monkeypatch.setattr("scientist.freshness.HISTORY_LIMIT", 1)
    report = audit(ResearchRepository(repo))
    assert report["incomplete"]
    assert [f["code"] for f in report["findings"]] == ["history_limited"]


def test_shallow_never_invents_evidence_and_deepening_rechecks_same_tip(repo, tmp_path):
    record(repo)
    result(repo)
    dest = tmp_path / "clone"
    run_git(
        repo, "clone", "-q", "--depth=1", "--branch=experiments/study", repo.as_uri(), str(dest)
    )
    research = ResearchRepository(dest)
    assert set(findings(research)) == {"history_limited"}
    run_git(dest, "fetch", "-q", "--unshallow")
    assert set(findings(research)) == {"blog_behind", "journal_behind"}


def test_threshold_specific_to_in_progress_and_never_cached(repo, monkeypatch, capsys):
    past = (datetime.now(UTC) - timedelta(days=15, hours=1)).isoformat(timespec="seconds")
    monkeypatch.setenv("GIT_COMMITTER_DATE", past)
    record(repo, "study", status="in_progress")
    record(repo, "done", status="completed")
    record(repo, "legacy")
    research = ResearchRepository(repo)
    assert "inactive" not in findings(research)
    report = audit(research, inactive_days=15)
    idle = [row for row in report["findings"] if row["code"] == "inactive"]
    assert [row["experiment_id"] for row in idle] == ["study"]
    assert datetime.fromisoformat(idle[0]["last_commit_at"]) == datetime.fromisoformat(past)
    assert main(["--repo", str(repo), "audit", "--inactive-days", "15"]) == 0
    assert json.loads(capsys.readouterr().out) == report
    with TestClient(create_app(repo)) as client:
        assert client.get("/api/audit?inactive_days=15").json() == report
        for value in ("0", "-10", "3651", "test"):
            assert client.get(f"/api/audit?inactive_days={value}").status_code in {400, 422}
    with pytest.raises(InvalidArgumentError):
        audit(research, inactive_days=-1)


def snapshot(pin, *keys):
    return {
        "runs": [
            dict(
                experiment_id="study",
                run_id=key,
                state="completed",
                source_commit=pin,
                exit_status=0,
            )
            for key in keys
        ],
        "pending_count": 0,
        "overflow_count": 0,
        "unverified_count": 0,
    }


def test_run_matching_exact_evidence_only_and_partial_counts(repo):
    pin = record(
        repo,
        journal="""[rex:linked](proof.json) [rex:broken](missing.json)
`[rex:example](proof.json)` [rex:external](https://example.com)
""",
    )
    (repo / "proof.json").write_text("proof")
    result(repo, "job-12/data.bin")
    data = snapshot(pin, "job-1", "job-12", "linked", "broken", "example", "external")
    for state in ("running", "failed", "interrupted"):
        data["runs"].append(dict(data["runs"][0], run_id=state, state=state))
    data["runs"].append(dict(data["runs"][0], run_id="unsure", exit_status=None))
    data["runs"].append(dict(data["runs"][0], run_id="stale", stale=True))
    data["pending_count"] = 3
    report = audit(ResearchRepository(repo), read_runs=lambda: data)
    assert report["incomplete"]
    assert report["run_check"] == {
        "status": "partial",
        "checked": 6,
        "pending": 3,
        "overflow": 0,
        "unverified": 2,
    }
    unlinked = [f for f in report["findings"] if f["code"] == "unlinked_run"]
    assert [f["run_id"] for f in unlinked] == ["job-1", "broken", "example", "external"]
    assert all(f["evidence_commit"] == pin and f["commit"] != pin for f in unlinked)


def test_rex_opt_in_guard_parity_and_no_false_missing_on_error(repo, monkeypatch, capsys):
    pin = record(repo)
    calls = []

    def read(self, path, experiment, recheck):
        calls.append(path)
        if len(calls) > 2:
            raise RunnerError("secret")
        return snapshot(pin, "cpu-1")

    monkeypatch.setattr(monitor.RunCache, "read", read)
    url = "/api/audit?include_runs=true"
    headers = {"X-Scientist-Monitor": "1"}
    with TestClient(create_app(repo)) as client:
        assert client.get(url, headers=headers).status_code == 404
    with TestClient(create_app(repo, monitor_runs=True)) as client:
        assert client.get("/api/audit").json()["run_check"]["status"] == "off"
        assert client.get(url).status_code == 403
        assert (
            client.get(url, headers={**headers, "Sec-Fetch-Site": "cross-site"}).status_code == 403
        )
        assert not calls
        report = client.get(url, headers=headers).json()
        assert report["run_check"]["checked"] == 1
        assert main(["--repo", str(repo), "audit", "--include-runs"]) == 0
        assert json.loads(capsys.readouterr().out) == report
        response = client.get(url, headers=headers)
        assert response.json()["run_check"]["status"] == "unavailable"
        assert response.json()["incomplete"] and not response.json()["findings"]
        assert "secret" not in response.text


def test_changed_head_and_unreadable_inventory_skip_run_findings(repo, monkeypatch):
    pin = record(repo)

    def moved():
        advance_branch(repo, "experiments/study", "notes", "concurrent update")
        return snapshot(pin, "cpu-1")

    research = ResearchRepository(repo)
    report = audit(research, read_runs=moved)
    assert report["run_check"]["status"] == "changed" and report["incomplete"]
    assert not report["findings"]
    (repo / "experiment.md").write_bytes(b"\0")
    commit(repo)
    report = audit(research, read_runs=lambda: snapshot(pin, "cpu-1"))
    assert report["run_check"]["status"] == "partial"
    assert not any(f["code"] == "unlinked_run" for f in report["findings"])


def test_health_and_run_dashboard_share_verified_controller_cache(repo, tmp_path, monkeypatch):
    pin = record(repo)
    result(repo, "cpu-1/data.csv")
    run_git(repo, "remote", "add", "origin", "https://github.com/example/lab.git")
    rex = tmp_path / "rex"
    rex.write_text(
        """#!/usr/bin/env python3
import json, sys
from pathlib import Path
with Path(__file__).with_name("calls").open("a") as f:
    print(" ".join(sys.argv[1:]), file=f)
url = "https://github.com/example/lab.git"
if sys.argv[1] == "--version":
    print("rex 0.1.0")
elif sys.argv[1] == "list":
    print(json.dumps([dict(repository=url, run_id=i) for i in ("cpu-1", "cpu-2", "wrong")]))
else:
    key = sys.argv[-1]
    assert sys.argv[1:4] == ["inspect", "--json", "--"]
    link = dict(experiment_id="study", branch="experiments/study",
                source_commit="PIN" if key != "wrong" else "bad",
                repository="github.com/example/lab")
    manifest = dict(repository=url, resolved_commit="PIN", run_id=key, host="SECRET",
                    exit_status=0, configuration=dict(provenance=dict(scientist=link)))
    print(json.dumps(dict(manifest=manifest, status=dict(state="completed"))))
""".replace("PIN", pin)
    )
    rex.chmod(0o700)
    monkeypatch.setenv("SCIENTIST_REX", str(rex))
    headers = {"X-Scientist-Monitor": "1"}
    calls = tmp_path / "calls"
    with TestClient(create_app({"lab": repo}, monitor_runs=True)) as client:
        assert client.get("/api/audit?repo=lab").status_code == 200
        assert not calls.exists()
        response = client.get("/api/audit?repo=lab&include_runs=true", headers=headers)
        assert "SECRET" not in response.text
        data = response.json()
        assert data["run_check"]["checked"] == 2
        assert [f["run_id"] for f in data["findings"] if f["code"] == "unlinked_run"] == ["cpu-2"]
        assert client.get("/api/runs?repo=lab", headers=headers).status_code == 200
        assert calls.read_text().count("inspect --json") == 3


def test_transient_history_error_retries_without_losing_other_checks(repo, monkeypatch):
    from scientist import freshness
    from scientist.errors import GitError

    record(repo)
    result(repo)
    research = ResearchRepository(repo)
    attempts = []

    def check(*args):
        attempts.append(1)
        if len(attempts) == 1:
            raise GitError("temporarily unavailable")
        return freshness.newer_results(*args)

    monkeypatch.setattr("scientist.audit.newer_results", check)
    assert set(findings(research)) == {"history_limited"}
    for _ in range(2):
        assert set(findings(research)) == {"journal_behind", "blog_behind"}
    assert len(attempts) == 2


def test_repaired_manifest_with_unreadable_owner_is_partial(repo):
    record(repo)
    result(repo)
    manifest = (repo / "experiment.json").read_text()
    advance_branch(repo, "experiments/study", "experiment.json", "invalid")
    advance_branch(repo, "experiments/study", "experiment.json", manifest)
    report = audit(ResearchRepository(repo))
    assert report["incomplete"]
    assert [item["code"] for item in report["findings"]] == ["history_limited"]


def test_first_manifest_is_a_known_boundary_for_existing_results(repo):
    (repo / "experiment.md").write_text("Prior notes")
    (repo / "blog.md").write_text("Prior blog")
    (repo / "references.md").write_text("Prior sources")
    commit(repo)
    result(repo)
    add_experiment(repo, "study")
    report = audit(ResearchRepository(repo))
    assert not report["incomplete"]
    assert not report["findings"]
