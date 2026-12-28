"""Explorer refreshes must match fresh discovery at each captured ref view."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import pytest
from conftest import (
    add_experiment,
    advance_branch,
    commit_manifest,
    init_repo,
    manifest_dict,
    parent_ref,
    run_git,
)
from fastapi.testclient import TestClient

from scientist import GraphError, ManifestError, ResearchRepository
from scientist.api import create_app
from scientist.graph_cache import GraphCache


def check(repo):
    actual = repo.get_graph()
    fresh = ResearchRepository(repo.path)
    assert actual == fresh.get_graph()
    assert repo.commit_dates(actual) == fresh.commit_dates(actual)
    return actual


def test_refresh_reads_only_new_tips_and_affected_ancestry(diamond_repo):
    rr = ResearchRepository(diamond_repo, graph_cache=GraphCache())
    initial = check(rr)
    git = rr._git
    with (
        patch.object(git, "batch_entries", wraps=git.batch_entries) as reads,
        patch.object(git, "merge_base_is_ancestor", wraps=git.merge_base_is_ancestor) as ancestry,
        patch.object(git, "run", wraps=git.run) as calls,
    ):
        assert check(rr) == initial
        assert [call.args[0] for call in calls.call_args_list] == ["for-each-ref"]
        calls.reset_mock()
        root = advance_branch(diamond_repo, "experiments/baseline", "metrics", "1")
        advanced = check(rr)
        assert advanced.edges == initial.edges
        reads.assert_called_once_with([root], "experiment.json")
        ancestry.assert_called_once()
        assert [
            call.kwargs["input_bytes"] for call in calls.call_args_list if call.args[0] == "log"
        ] == [(root + "\n").encode()]

        leaf = advance_branch(diamond_repo, "experiments/joint-study", "metrics", "2")
        check(rr)
        assert reads.call_count == 2
        reads.assert_called_with([leaf], "experiment.json")
        assert ancestry.call_count == 1
        assert rr.commit_dates(initial) == ResearchRepository(diamond_repo).commit_dates(initial)


def test_rewiring_removal_invalid_updates_and_recovery(diamond_repo):
    rr = ResearchRepository(diamond_repo, graph_cache=GraphCache())
    check(rr)
    original = run_git(diamond_repo, "rev-parse", "experiments/baseline").strip()
    branch = "experiments/new"
    add_experiment(diamond_repo, "new", parents=[parent_ref(diamond_repo, "baseline")])
    assert len(check(rr).edges) == 5
    commit_manifest(
        diamond_repo, branch, manifest_dict("new", parents=[parent_ref(diamond_repo, "gaussian")])
    )
    assert len(check(rr).edges) == 5
    run_git(diamond_repo, "checkout", "--quiet", "main")
    run_git(diamond_repo, "branch", "-D", branch)
    assert len(check(rr).edges) == 4

    commit_manifest(
        diamond_repo,
        "experiments/baseline",
        manifest_dict("baseline", parents=[parent_ref(diamond_repo, "joint-study")]),
    )
    with pytest.raises(GraphError, match="cycle"):
        rr.get_graph()
    advance_branch(diamond_repo, "experiments/baseline", "experiment.json", "broken")
    with pytest.raises(ManifestError):
        rr.get_graph()
    run_git(diamond_repo, "checkout", "--quiet", "main")
    run_git(diamond_repo, "branch", "-D", "experiments/baseline")
    with pytest.raises(GraphError, match="missing"):
        rr.get_graph()
    run_git(diamond_repo, "branch", "experiments/baseline", original)
    check(rr)


def test_old_pin_rejected_after_history_rewrite_and_wrong_parent(repo):
    pin = add_experiment(repo, "root")
    add_experiment(repo, "other")
    add_experiment(repo, "leaf", parents=[parent_ref(repo, "root")])
    advance_branch(repo, "experiments/root", "results", "1")
    rr = ResearchRepository(repo, graph_cache=GraphCache())
    check(rr)
    add_experiment(repo, "wrong", parents=[{**parent_ref(repo, "other"), "commit": pin}])
    with pytest.raises(GraphError, match="manifest ID"):
        rr.get_graph()
    run_git(repo, "checkout", "--quiet", "main")
    run_git(repo, "branch", "-D", "experiments/wrong", "experiments/root")
    add_experiment(repo, "root", title="unrelated")
    with pytest.raises(GraphError, match="reachable"):
        rr.get_graph()


def test_caller_changes_do_not_leak_and_concurrent_requests_share_discovery(diamond_repo):
    rr = ResearchRepository(diamond_repo, graph_cache=GraphCache())
    barrier = Barrier(6)

    def simultaneous():
        barrier.wait(timeout=10)
        return rr.get_graph()

    with patch.object(rr._git, "batch_entries", wraps=rr._git.batch_entries) as reads:
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(simultaneous) for _ in range(6)]
            graphs = [f.result(timeout=20) for f in futures]
        reads.assert_called_once()
    graph = graphs[0]
    graph.nodes[0].manifest.tags.append("mutated")
    graph.edges[0].source = "mutated"
    graph.nodes[-1].manifest.parents.clear()
    rr.commit_dates(graph).clear()
    assert graphs[1] == check(rr)
    assert graph != graphs[1]


def test_overrides_bypass_reuse_even_with_identical_tips(repo):
    tip = add_experiment(repo, "root", title="original")
    rr = ResearchRepository(repo, graph_cache=GraphCache())
    original = check(rr)
    replacement = commit_manifest(
        repo, "experiments/root", manifest_dict("root", title="replacement")
    )
    run_git(repo, "checkout", "--quiet", "main")
    run_git(repo, "branch", "-f", "experiments/root", tip)
    run_git(repo, "replace", tip, replacement)
    assert check(rr).nodes[0].manifest.title == "replacement"
    run_git(repo, "replace", "-d", tip)
    assert check(rr) == original

    shallow = repo / ".git" / "shallow"
    shallow.write_text(tip + "\n")
    with patch.object(rr._git, "batch_entries", wraps=rr._git.batch_entries) as reads:
        check(rr)
        check(rr)
        assert reads.call_count == 2
    shallow.unlink()
    assert check(rr) == original


def test_lru_eviction_and_oversized_snapshot_fallback(tmp_path):
    cache = GraphCache(max_repos=2, max_bytes=4096)
    repos = []
    for name in ["a", "b", "c"]:
        path = init_repo(tmp_path / name)
        add_experiment(path, "base", title=name)
        repos.append(ResearchRepository(path, graph_cache=cache))
    a, b, c = repos
    for rr in [a, b, a, c]:
        check(rr)
    assert cache.get(b._git) is None
    assert cache.get(a._git) is not None
    commit_manifest(a.path, "experiments/base", manifest_dict("base", description="a" * 5000))
    assert check(a).nodes[0].manifest.description == "a" * 5000
    assert cache.get(a._git) is None
    assert cache.get(c._git) is not None
    assert check(b).nodes[0].manifest.title == "b"


def test_http_graph_separates_aliases_and_never_serves_stale_data(tmp_path):
    paths = {name: init_repo(tmp_path / name) for name in ("left", "right")}
    for name, path in paths.items():
        add_experiment(path, "trial", title=name)
    app = create_app(paths)
    with TestClient(app) as client:
        left = "/api/graph?repo=left"
        right = "/api/graph?repo=right"
        with patch.object(
            app.state.repo._git, "batch_entries", wraps=app.state.repo._git.batch_entries
        ) as reads:
            first = client.get(left)
            assert first.headers["cache-control"] == "no-store"
            assert client.get(right).json()["nodes"][0]["manifest"]["title"] == "right"
            assert first.json() == client.get(left).json()
            reads.assert_called_once()
        advance_branch(paths["left"], "experiments/trial", "experiment.json", "oops")
        bad = client.get(left)
        assert bad.status_code == 409
        assert bad.json()["error"]["code"] == "invalid_manifest"
        assert client.get(right).status_code == 200
        commit_manifest(paths["left"], "experiments/trial", manifest_dict("trial", title="fixed"))
        assert client.get(left).json()["nodes"][0]["manifest"]["title"] == "fixed"


def test_incremental_benchmark_checks_full_result_parity():
    script = Path(__file__).resolve().parents[1] / "benchmarks/git_reads/benchmark.py"
    report = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                str(script),
                "--nodes",
                "8",
                "--history",
                "3",
                "--repeat",
                "2",
                "--incremental",
            ],
            timeout=60,
        )
    )
    comparisons = report["refresh"]
    for name, scenario in comparisons.items():
        assert scenario["incremental"]["result_sha256"] == scenario["full"]["result_sha256"]
        commands = scenario["incremental"]["git_commands"]
        if name == "unchanged":
            assert commands == {"for-each-ref": 1}
        else:
            assert commands["log"] == 1
            assert commands.get("merge-base", 0) == int(name == "parent_advance")
