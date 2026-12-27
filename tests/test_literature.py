"""Literature discovery must preserve provenance without guessing scientific intent."""

import json
from urllib.parse import parse_qs, urlsplit

from conftest import add_experiment, advance_branch, parent_ref, run_git
from fastapi.testclient import TestClient

from scientist.api import create_app
from scientist.cli import main
from scientist.literature import literature
from scientist.repository import MAX_PREVIEW_BYTES, ResearchRepository

PAPER = """# References

**R1. Deep Reinforcement Learning with Double Q-learning**

Hado van Hasselt, Arthur Guez, and David Silver. AAAI 2016.

**Relationship** extends and implements. Equation (3) defines the DQN target.
[arXiv v3](https://arxiv.org/abs/1509.06461v3) · [AAAI DOI](https://doi.org/10.1609/aaai.v30i1.10295)
"""


def cite(repo, name, text):
    add_experiment(repo, name)
    return advance_branch(repo, f"experiments/{name}", "references.md", text)


def scan(repo):
    return literature(ResearchRepository(repo))


def all_rows(report):
    return [entry for paper in report["papers"] for entry in paper["references"]]


def test_legacy_versioned_and_doi_only_are_one_work(repo):
    pin = cite(repo, "alpha", PAPER)
    cite(repo, "beta", "- [Double Q](https://arxiv.org/pdf/1509.06461v2.pdf)")
    cite(repo, "gamma", "Replication? See DOI: 10.1609/AAAI.V30I1.10295.")
    (repo / "references.md").write_text("uncommitted")
    report = scan(repo)
    assert report["counts"]["papers"] == 1
    assert report["counts"]["explicit"] == 1
    refs = {row["experiment_id"]: row for row in all_rows(report)}
    assert refs["alpha"]["roles"] == ["extension", "implementation"]
    assert refs["alpha"]["label"] == "R1"
    assert refs["alpha"]["line"] == 3
    assert refs["alpha"]["commit"] == pin
    assert "https://arxiv.org/abs/1509.06461v3" in refs["alpha"]["links"]
    assert refs["beta"]["links"] == ["https://arxiv.org/abs/1509.06461v2"]
    assert refs["beta"]["status"] == refs["gamma"]["status"] == "unspecified"
    assert "uncommitted" not in str(report)


def test_inherited_declarations_use_pinned_scientific_parent(repo):
    cite(repo, "base", PAPER)
    pin = parent_ref(repo, "base", "replicates")
    add_experiment(repo, "child", parents=[pin], base="experiments/base")
    advance_branch(
        repo, "experiments/child", "references.md", PAPER + "\n## R2. Another\narXiv:2001.01234"
    )
    advance_branch(repo, "experiments/base", "references.md", "No references identified yet.")
    refs = {row["label"]: row for row in all_rows(scan(repo))}
    assert refs["R1"]["status"] == "review"
    assert not refs["R1"]["roles"]
    assert "pinned parent" in str(refs["R1"]["issues"])
    assert refs["R2"]["status"] == "unspecified"


def test_annotations_are_local_and_no_outcome_is_inferred(repo):
    cite(
        repo,
        "trial",
        """## R1. Same name
- Source: https://arxiv.org/abs/2001.01234
- Relationship: replicates
- Outcome: supported

## R2. Same name
- Source: https://arxiv.org/abs/2001.01235
- Relationship: background
- Relationship: replication

## R3. No identifier
- Relationship: reproduces

## R4. Another
- Source: https://arxiv.org/abs/2001.01236
- Relationship: does not replicate

## R5. Related
- Source: https://arxiv.org/abs/2001.01237
- Evidence: [data](results/missing.csv)

## R6. Citation
[Background](https://arxiv.org/abs/2001.01238)
We replicate and extend previous work.
""",
    )
    report = scan(repo)
    refs = {row["label"]: row for row in all_rows(report)}
    assert len(report["papers"]) == 6
    assert refs["R1"]["roles"] == ["replication"]
    assert "outcome" not in refs["R1"]
    for label in ("R2", "R3", "R4", "R5"):
        assert refs[label]["status"] == "review"
        assert refs[label]["roles"] == []
    assert refs["R6"]["status"] == "unspecified"


def test_conflicting_aliases_do_not_merge(repo):
    cite(repo, "one", PAPER)
    cite(repo, "two", PAPER.replace("10.1609/aaai.v30i1.10295", "10.1234/different"))
    cite(repo, "three", "- arXiv:1509.06461")
    report = scan(repo)
    assert report["counts"]["review"] == 2
    assert report["counts"]["papers"] == 3
    assert report["counts"]["explicit"] == 0


def test_pdfs_use_git_blob_identity_and_download_only(repo):
    cite(repo, "one", "- [A paper](papers/A%20B.pdf)\n- [No](papers/link.pdf)")
    (repo / "papers").mkdir()
    pdf = b"%PDF-1.7\nexample"
    (repo / "papers/A B.pdf").write_bytes(pdf)
    (repo / "papers/link.pdf").symlink_to("A B.pdf")
    (repo / "papers/invalid.pdf").write_text("<html>")
    run_git(repo, "add", "papers")
    run_git(repo, "commit", "-qm", "papers")
    sha = run_git(repo, "rev-parse", "HEAD").strip()
    add_experiment(repo, "two")
    (repo / "papers").mkdir(exist_ok=True)
    (repo / "papers/other.pdf").write_bytes(pdf)
    run_git(repo, "add", "papers")
    run_git(repo, "commit", "-qm", "orphan PDF")
    report = scan(repo)
    group = next(p for p in report["papers"] if p["title"] == "A paper")
    assert len(group["references"]) == 2
    assert report["counts"]["missing"] == 1
    assert report["counts"]["review"] == 1
    with TestClient(create_app(repo)) as client:
        url = "/api/experiments/one/file/pdf"
        response = client.get(url, params={"path": "papers/A B.pdf", "commit": sha})
        assert response.content == pdf
        assert response.headers["content-disposition"].startswith("attachment")
        assert response.headers["x-content-type-options"] == "nosniff"
        for path in (
            "papers/link.pdf",
            "papers/invalid.pdf",
            "../papers/A B.pdf",
            "experiment.json",
        ):
            assert client.get(url, params={"path": path, "commit": sha}).is_error
        assert client.get(url, params={"path": "papers/A B.pdf", "commit": "HEAD"}).is_error


def test_missing_oversized_symlink_and_empty(repo):
    cite(repo, "large", "x" * (MAX_PREVIEW_BYTES + 1))
    cite(repo, "empty", "No references identified yet.")
    add_experiment(repo, "missing")
    add_experiment(repo, "linked")
    (repo / "references.md").symlink_to("README.md")
    run_git(repo, "add", "references.md")
    run_git(repo, "commit", "-qm", "unsupported")
    report = scan(repo)
    assert report["incomplete"]
    assert not report["papers"]
    assert report["counts"]["missing"] == 1
    assert len(report["problems"]) == 3


def test_cli_audit_alias_and_api_share_exact_sources(repo, capsys, tmp_path):
    pin = cite(repo, "one", "- [Legacy](https://arxiv.org/abs/1901.12345)")
    config = tmp_path / "repos.toml"
    config.write_text(f'[repositories]\nlab = "{repo}"\n')
    args = ["--repos", str(config), "--repo", "@lab", "literature"]
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert main([*args, "audit"]) == 0
    audit = json.loads(capsys.readouterr().out)
    assert audit["findings"] == all_rows(report)
    link = urlsplit(audit["findings"][0]["url"])
    assert link.path == "/repos/lab/experiments/one"
    assert parse_qs(link.query) == {"file": ["references.md"], "line": ["1"], "commit": [pin]}
    with TestClient(create_app({"lab": repo})) as client:
        response = client.get("/api/literature?repo=lab")
        assert response.json() == report
        assert response.headers["cache-control"] == "no-store"
        assert client.get("/api/literature?repo=missing").status_code == 404
        assert (
            client.get("/api/literature", headers={"Sec-Fetch-Site": "cross-site"}).status_code
            == 403
        )


def test_repeated_paper_with_different_declarations_requires_review(repo):
    cite(
        repo,
        "trial",
        """## R1. Example
arXiv:1701.00001v1
Relationship: replication
## R2. Alternate title
arXiv:1701.00001v2
Relationship: background
""",
    )
    report = scan(repo)
    assert report["counts"]["papers"] == 1
    assert report["counts"]["review"] == 2
    assert all(not row["roles"] for row in all_rows(report))


def test_parent_role_survives_edits_but_child_is_not_credited(repo):
    cite(repo, "base", PAPER)
    add_experiment(repo, "child", parents=[parent_ref(repo, "base")])
    advance_branch(repo, "experiments/child", "references.md", PAPER.replace("R1.", "R7."))
    refs = {row["experiment_id"]: row for row in all_rows(scan(repo))}
    assert refs["base"]["status"] == "explicit"
    assert refs["child"]["status"] == "review"
    assert not refs["child"]["roles"]


def test_loose_links_ignored_examples_and_partial_limits(repo, monkeypatch):
    cite(
        repo,
        "alpha",
        """# References
- arXiv:2101.01234
- arXiv:2102.01234v4
<!--
Relationship: replicates
-->
~~~markdown
## R1. Ignored
arXiv:2103.01234
Relationship: reproduces
~~~
""",
    )
    report = scan(repo)
    assert report["counts"]["papers"] == report["counts"]["unspecified"] == 2
    monkeypatch.setattr("scientist.literature.MAX_ENTRIES", 1)
    partial = scan(repo)
    assert partial["incomplete"]
    assert len(partial["papers"]) == 1


def test_known_alias_does_not_absorb_a_multi_paper_entry(repo):
    cite(repo, "one", PAPER)
    cite(
        repo,
        "two",
        "## R1. Mixed\narXiv:1509.06461 and arXiv:1901.00001\nRelationship: replicates",
    )
    groups = {paper["id"]: paper["references"] for paper in scan(repo)["papers"]}
    assert [r["experiment_id"] for r in groups["arxiv:1509.06461"]] == ["one"]
    assert groups["entry:two:1"][0]["status"] == "review"


def test_edited_pdf_only_reference_checks_pinned_blob_after_rename(repo):
    original = "## R1. Paper\n[PDF](papers/original.pdf)\nRelationship: replicates"
    cite(repo, "base", original)
    (repo / "papers").mkdir()
    advance_branch(repo, "experiments/base", "papers/original.pdf", "%PDF-1.7\noriginal")
    add_experiment(repo, "child", parents=[parent_ref(repo, "base")], base="experiments/base")
    run_git(repo, "mv", "papers/original.pdf", "papers/renamed.pdf")
    advance_branch(
        repo, "experiments/child", "references.md", original.replace("original", "renamed")
    )
    advance_branch(repo, "experiments/base", "papers/original.pdf", "%PDF-1.7\nchanged")
    refs = {row["experiment_id"]: row for row in all_rows(scan(repo))}
    assert refs["base"]["status"] == "explicit"
    assert refs["child"]["status"] == "review"
    assert refs["child"]["roles"] == []
    assert "Same relationship as a pinned parent" in refs["child"]["issues"]
