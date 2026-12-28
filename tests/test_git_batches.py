"""Regression tests for bounded, commit-pinned Git reads."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import add_experiment, advance_branch, init_repo, manifest_dict, parent_ref, run_git

from scientist import GitError, GraphError, ManifestError, ResearchRepository
from scientist.git import Git


def test_benchmark_reports_bounded_process_counts_and_stable_results():
    script = Path(__file__).resolve().parents[1] / "benchmarks/git_reads/benchmark.py"
    raw = subprocess.check_output(
        [sys.executable, str(script), "--nodes", "12", "--history", "20", "--repeat", "2"],
        text=True,
        timeout=60,
    )
    report = json.loads(raw)
    results = report["results"]
    # Allow the portable Git fallback. No noisy wall-clock thresholds in CI.
    for case, ceiling in {
        "heads": 1,
        "graph": 5,
        "historical_graph": 10,
        "history": 6,
        "files_at_tip": 6,
    }.items():
        sample = results[case]
        assert len(sample["samples_ms"]) == 2
        assert sample["python_peak_bytes"] > 0
        assert len(sample["result_sha256"]) == 64
        assert sum(sample["git_commands"].values()) == sample["git_processes"] <= ceiling
    assert results["graph"]["result_sha256"] != results["historical_graph"]["result_sha256"]
    assert results["historical_graph"]["git_commands"]["merge-base"] == 1
    assert "merge-base" not in results["graph"]["git_commands"]


def test_historical_pins_are_checked_once_per_identity_and_rechecked_after_ref_moves(
    repo, monkeypatch
):
    first = add_experiment(repo, "root")
    for child in ["a", "b"]:
        add_experiment(repo, child, parents=[parent_ref(repo, "root")])
    rr = ResearchRepository(repo)
    checked = []
    ancestry = rr._git.merge_base_is_ancestor

    def track(pin, head):
        checked.append((pin, head))
        return ancestry(pin, head)

    monkeypatch.setattr(rr._git, "merge_base_is_ancestor", track)
    assert len(rr.get_graph().edges) == 2
    assert checked == []
    tip = advance_branch(repo, "experiments/root", "scores", "2")
    assert {e.source_commit for e in rr.get_graph().edges} == {first}
    assert checked == [(first, tip)]
    run_git(repo, "checkout", "--quiet", "main")
    run_git(repo, "branch", "-D", "experiments/root")
    add_experiment(repo, "root", title="unrelated")
    with pytest.raises(GraphError, match="reachable"):
        rr.get_graph()


def test_shared_historical_oid_cannot_be_used_for_a_different_parent(repo):
    first = add_experiment(repo, "base")
    add_experiment(repo, "other")
    add_experiment(repo, "a", parents=[parent_ref(repo, "base")])
    add_experiment(repo, "b", parents=[{**parent_ref(repo, "other"), "commit": first}])
    advance_branch(repo, "experiments/base", "scores", "2")
    with pytest.raises(GraphError, match="manifest ID"):
        ResearchRepository(repo).get_graph()


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("object_format", ["sha1", "sha256"])
def test_history_skips_invalid_entries_and_preserves_order(
    tmp_path, monkeypatch, legacy, object_format
):
    repo = init_repo(tmp_path / "lab", object_format=object_format)
    branch = "experiments/base"
    first = add_experiment(repo, "base")
    second = advance_branch(repo, branch, "a\nfile", "1")
    advance_branch(repo, branch, "experiment.json", "{bad json")
    advance_branch(repo, branch, "experiment.json", json.dumps(manifest_dict("other")))
    last = advance_branch(repo, branch, "experiment.json", json.dumps(manifest_dict("base")))
    rr = ResearchRepository(repo)
    if legacy:
        monkeypatch.setattr(rr._git, "batch_entries", rr._git._legacy_entries)
    monkeypatch.setattr("scientist.repository._MANIFEST_BATCH", 2)
    assert [item["commit"] for item in rr.list_commits("base")] == [last, second, first]
    advance_branch(repo, branch, "experiment.json", "bad")
    with pytest.raises(ManifestError, match="not valid JSON"):
        rr.list_commits("base")


def test_same_blob_is_decoded_once_but_each_commit_is_returned(repo, monkeypatch):
    add_experiment(repo, "base")
    for i in range(5):
        advance_branch(repo, "experiments/base", "result", str(i))
    rr = ResearchRepository(repo)
    parsed = []
    parse = rr._parse_manifest

    def track(raw, branch):
        parsed.append(branch)
        return parse(raw, branch)

    monkeypatch.setattr(rr, "_parse_manifest", track)
    assert len(rr.list_commits("base")) == 6
    assert len(parsed) == 1


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("problem", ["oversized", "symlink", "gitlink", "directory"])
def test_invalid_entries_are_rejected_before_reading_blobs(repo, monkeypatch, problem, legacy):
    initial = add_experiment(repo, "base")
    path = repo / "experiment.json"
    path.unlink()
    if problem == "symlink":
        path.symlink_to("README.md")
    elif problem == "oversized":
        path.write_bytes(b"x" * (256 * 1024 + 1))
    elif problem == "directory":
        path.mkdir()
        (path / "file").touch()
    if problem == "gitlink":
        run_git(repo, "update-index", "--add", "--cacheinfo", f"160000,{initial},experiment.json")
    else:
        run_git(repo, "add", "-A")
    run_git(repo, "commit", "-qm", "invalid file")
    rr = ResearchRepository(repo)
    if legacy:
        monkeypatch.setattr(rr._git, "batch_entries", rr._git._legacy_entries)
    read_group = rr._git._read_group

    def check(kind, sizes):
        assert kind != "blob"
        return read_group(kind, sizes)

    monkeypatch.setattr(rr._git, "_read_group", check)
    with pytest.raises(ManifestError, match=r"experiment\.json"):
        rr.get_graph()
    with pytest.raises(ManifestError, match=r"experiment\.json"):
        rr.list_commits("base")


def test_bounded_binary_frames_and_strict_metadata(repo, monkeypatch):
    git = Git(repo / ".git")
    sizes = {}
    for value in ["first\nline", "second\nline"]:
        (repo / "sample").write_text(value)
        oid = run_git(repo, "hash-object", "-w", "sample").strip()
        sizes[oid] = len(value)
    monkeypatch.setattr("scientist.git._BATCH_BYTES", 12)
    calls = []
    read = git.run_checked

    def track(*args, **kwargs):
        calls.append(kwargs["input_bytes"])
        return read(*args, **kwargs)

    monkeypatch.setattr(git, "run_checked", track)
    assert [raw for _, raw in git.batch_objects("blob", sizes)] == [b"first\nline", b"second\nline"]
    assert len(calls) == 2
    oid = next(iter(sizes))
    header = f"{oid} blob 3\n".encode()
    for bad in [b"", header + b"ab", header + b"abc\nextra", header.replace(b"blob", b"tree")]:
        monkeypatch.setattr(git, "run_checked", lambda *args, value=bad, **kwargs: value)
        with pytest.raises(GitError):
            list(git.batch_objects("blob", {oid: 3}))
    with pytest.raises(GitError):
        git.batch_entries([oid + "\nHEAD"], "experiment.json")
