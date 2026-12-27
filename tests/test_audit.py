"""Health findings describe the committed tree and never mutate an experiment."""

import json
from urllib.parse import parse_qs, urlsplit

from conftest import add_experiment, advance_branch, init_repo, manifest_dict, run_git
from fastapi.testclient import TestClient

from scientist.api import create_app
from scientist.audit import audit
from scientist.cli import main
from scientist.errors import ListingLimitError
from scientist.repository import MAX_PREVIEW_BYTES, ResearchRepository


def record(repo, name="study", *, status=None, journal="Question"):
    add_experiment(repo, name)
    if status:
        manifest = {**manifest_dict(name), "status": status}
        (repo / "experiment.json").write_text(json.dumps(manifest))
    (repo / "experiment.md").write_text(journal)
    (repo / "blog.md").write_text("Overview")
    (repo / "references.md").write_text("No references identified yet.")
    return commit(repo)


def commit(repo):
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-qm", "research record")
    return run_git(repo, "rev-parse", "HEAD").strip()


def test_missing_and_blank_conventions_are_advisory(repo):
    add_experiment(repo, "legacy")
    record(repo, "new", status="proposed", journal="  \n")
    report = audit(ResearchRepository(repo))
    assert report["counts"] == {
        "experiments": 2,
        "scanned": 2,
        "affected": 2,
        "warnings": 3,
        "info": 1,
        "errors": 0,
    }
    assert not report["incomplete"]
    findings = {(f["path"], f["code"]): f["severity"] for f in report["findings"]}
    assert findings == {
        ("experiment.md", "missing_document"): "warning",
        ("references.md", "missing_document"): "warning",
        ("blog.md", "missing_document"): "info",
        ("experiment.md", "empty_document"): "warning",
    }


def test_completed_requires_nonempty_regular_results_and_ignores_worktree(repo):
    record(repo, status="completed")
    folder = repo / "results"
    folder.mkdir()
    (folder / ".gitkeep").write_text("placeholder")
    (folder / "link").symlink_to("../experiment.md")
    (folder / "empty.csv").touch()
    pin = commit(repo)
    (folder / "run").mkdir()
    (folder / "run/summary.json").write_text('{"score": 1}')
    before = run_git(repo, "status", "--porcelain")
    research = ResearchRepository(repo)
    report = audit(research)
    assert run_git(repo, "status", "--porcelain") == before
    assert report["revisions"] == {"study": pin}
    assert [f["code"] for f in report["findings"]] == ["missing_results"]
    commit(repo)
    assert {f["code"] for f in audit(research)["findings"]} == {"journal_behind", "blog_behind"}


def test_local_links_images_titles_and_exact_source_line(repo):
    record(
        repo,
        journal="""# Experiment
[plot](results/plot%201.png?raw=1#part)
[dir](./results/) [data](<results/plot 1.png> "title")
[normal](./results/../blog.md#heading) [section](#missing)
[article](https://example.com/a) [url](//host/x) [mail](mailto:a@b)
[outside](../other.md) [absolute](/root) [private](.env?token=hidden)
`[sample](wrong)` and ``[example](wrong)``
~~~md
[code](wrong)
~~~
<!-- [comment](wrong) -->
    [indented](wrong)
![figure](results/missing_(1).png "caption")
""",
    )
    (repo / "results").mkdir()
    (repo / "results/plot 1.png").write_bytes(b"image")
    (repo / "references.md").write_text("[pdf](papers/missing.pdf#page=2)")
    (repo / "blog.md").write_text("[score](results/score.csv?key=private)")
    pin = commit(repo)
    report = audit(ResearchRepository(repo), "lab")
    assert report["counts"]["errors"] == 3
    assert not report["incomplete"]
    assert "private" not in str(report)
    broken = [f for f in report["findings"] if f["code"] == "broken_link"]
    assert {f["target"] for f in broken} == {
        "results/missing_(1).png",
        "papers/missing.pdf",
        "results/score.csv",
    }
    for finding in broken:
        assert finding["code"] == "broken_link"
        link = urlsplit(finding["url"])
        assert link.path == "/repos/lab/experiments/study"
        assert parse_qs(link.query) == {
            "commit": [pin],
            "file": [finding["path"]],
            "line": ["13" if finding["path"] == "experiment.md" else "1"],
        }


def test_unreadable_sources_and_symlink_targets_are_partial(repo):
    record(repo, journal="[external data](alias/score.json)")
    (repo / "alias").symlink_to("/unavailable")
    (repo / "blog.md").unlink()
    (repo / "blog.md").symlink_to("experiment.md")
    (repo / "references.md").write_bytes(b"\x00bad")
    commit(repo)
    research = ResearchRepository(repo)
    report = audit(research)
    assert report["incomplete"]
    assert sorted(f["code"] for f in report["findings"]) == [
        "unreadable_document",
        "unreadable_document",
        "unsupported_link",
    ]
    assert not report["counts"]["errors"]
    advance_branch(repo, "experiments/study", "references.md", "x" * (MAX_PREVIEW_BYTES + 1))
    assert audit(research)["counts"]["info"] == 3


def test_cache_rechecks_only_advanced_tips_and_scopes_links(repo, monkeypatch):
    record(repo, "a", journal="[missing](a.txt)")
    record(repo, "b", journal="[missing](b.txt)")
    research = ResearchRepository(repo)
    calls = []
    read = research._tree_entries

    def tracked(commit):
        calls.append(commit)
        return read(commit)

    monkeypatch.setattr(research, "_tree_entries", tracked)
    first = audit(research, "lab")
    second = audit(research, "another")
    assert len(calls) == 2
    assert first["findings"][0]["url"].startswith("/repos/lab/")
    assert second["findings"][0]["url"].startswith("/repos/another/")
    head = advance_branch(repo, "experiments/b", "b.txt", "present")
    assert [f["experiment_id"] for f in audit(research)["findings"]] == ["a"]
    assert calls[2:] == [head]


def test_limits_do_not_report_false_success_or_missing_files(repo, monkeypatch):
    record(repo, "a", journal="[a](a.md) [b](b.md)")
    record(repo, "b")
    monkeypatch.setattr("scientist.audit.MAX_LINK_ISSUES", 1)
    monkeypatch.setattr("scientist.audit.MAX_BYTES", 1)
    report = audit(ResearchRepository(repo))
    assert report["incomplete"] and report["counts"]["scanned"] == 1
    assert {f["code"] for f in report["findings"]} == {"broken_link", "link_limit"}
    research = ResearchRepository(repo)

    def blocked(_commit):
        raise ListingLimitError("oversized")

    monkeypatch.setattr(research, "_tree_entries", blocked)
    report = audit(research)
    assert report["incomplete"]
    assert {f["code"] for f in report["findings"]} == {"inventory_unavailable"}


def test_cli_and_api_match_and_use_only_configured_alias(repo, tmp_path, capsys):
    other = init_repo(tmp_path / "other")
    record(repo, journal="[data](results/missing.csv)")
    config = tmp_path / "repos.toml"
    config.write_text(f'[repositories]\nlab = "{repo}"\n')
    assert main(["--repos", str(config), "--repo", "@lab", "audit"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["counts"]["errors"] == 1
    with TestClient(create_app({"other": other, "lab": repo})) as client:
        url = "/api/audit?repo=lab"
        response = client.get(url)
        assert response.json() == report
        assert response.headers["cache-control"] == "no-store"
        assert client.get("/api/audit?repo=other").json()["counts"]["experiments"] == 0
        assert client.get("/api/audit?repo=missing").status_code == 404
        assert client.get(url, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert client.get(url, headers={"Host": "other.example"}).status_code == 403


def test_report_cap_and_long_lines_flag_partial_coverage(repo, monkeypatch):
    record(repo, journal="x" * 8193 + "\n[missing](x.txt)")
    (repo / "blog.md").write_text("[a](one) [b](two)")
    commit(repo)
    research = ResearchRepository(repo)
    report = audit(research)
    assert report["incomplete"]
    assert {f["code"] for f in report["findings"]} == {"link_limit", "broken_link"}
    assert report["counts"]["errors"] == 2
    monkeypatch.setattr("scientist.audit.MAX_FINDINGS", 1)
    limited = audit(research)
    assert limited["incomplete"]
    assert len(limited["findings"]) == 1
