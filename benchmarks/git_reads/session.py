"""Measure retained Python allocations across repeated Explorer repository switches."""

from __future__ import annotations

import argparse
import gc
import json
import shutil
import tempfile
import tracemalloc
from array import array
from pathlib import Path
from unittest.mock import patch
from weakref import ref

from benchmark import Fixture, positive

from scientist import monitor
from scientist.graph_cache import GraphCache
from scientist.repository import ResearchRepository


def measure_session(root: Path, repos: int, nodes: int, rounds: int) -> dict:
    fixture = Fixture(root, nodes, 1)
    # Make a normal reader-sized file without copying 128 KiB into each experiment.
    blob = fixture.git("hash-object", "-w", "--stdin", data="x" * 131072)
    tree = fixture.trees[fixture.leaf]
    entries = fixture.git("ls-tree", tree)
    fixture.trees[fixture.leaf] = fixture.git(
        "mktree", data=f"{entries}\n100644 blob {blob}\tresults.txt\n"
    )
    fixture.advance(fixture.leaf)
    paths = [root]
    for index in range(1, repos):
        paths.append(shutil.copytree(root, root.parent / str(index)))

    cache = GraphCache()
    repositories = [ResearchRepository(path, graph_cache=cache) for path in paths]
    pin = fixture.tips[fixture.leaf]

    def cycle():
        for repo in repositories:
            graph = repo.get_graph()
            dates = repo.commit_dates(graph)
            repo.list_files(fixture.leaf, commit=pin)
            preview = repo.read_text(fixture.leaf, "results.txt", commit=pin)
            if len(graph.nodes) != nodes or pin not in dates or len(preview.content) != 131072:
                raise RuntimeError("Unexpected repository or preview result")

    # Preallocate measurements so each sample doesn't retain a new dict.
    retained = array("Q", [0]) * (rounds + 1)
    peak = array("Q", [0]) * (rounds + 1)
    tracemalloc.start()
    try:
        for i in range(rounds + 1):
            tracemalloc.reset_peak()
            cycle()
            gc.collect()
            retained[i], peak[i] = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    samples = [
        {"retained_bytes": used, "peak_bytes": high}
        for used, high in zip(retained, peak, strict=True)
    ]
    return {
        "repositories": repos,
        "nodes_per_repo": nodes,
        "warmup": samples[0],
        "rounds": samples[1:],
        "growth_bytes": samples[-1]["retained_bytes"] - samples[0]["retained_bytes"],
    }


def measure_registrations(repos: int, count: int, *, shared: bool) -> dict:
    """Exercise the registry and cache accounting without contacting rex or a worker."""
    paths = [Path(f"checkout-{i}") for i in range(repos)]

    def populate(cache, path, experiment_id, recheck):
        cache._sync({f"run-{i}": {} for i in range(count)}, "rex")
        return ref(cache)

    with patch.object(monitor.RunCache, "read", populate):
        gc.collect()
        tracemalloc.start()
        try:
            if shared:
                pool = monitor.RunCaches()
                refs = [pool.read(path, None, []) for path in paths]
            else:
                # Previous policy retained an independent cache for every checkout.
                separate = {path: monitor.RunCache() for path in paths}
                refs = [separate[path].read(path, None, []) for path in paths]
            gc.collect()
            retained, peak = tracemalloc.get_traced_memory()
            return {
                "registrations": sum(len(cache.records) for r in refs if (cache := r())),
                "retained_bytes": retained,
                "peak_bytes": peak,
            }
        finally:
            tracemalloc.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repos", type=positive, default=6)
    parser.add_argument("--nodes", type=positive, default=50)
    parser.add_argument("--rounds", type=positive, default=5)
    parser.add_argument("--registrations", type=positive, default=3000)
    parser.add_argument("--max-growth-kib", type=positive, help="Optional retained growth limit")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "0"
        path.mkdir()
        results = measure_session(path, args.repos, args.nodes, args.rounds)
    results["synthetic_runs"] = {
        "requested_per_repo": args.registrations,
        "separate": measure_registrations(args.repos, args.registrations, shared=False),
        "shared": measure_registrations(args.repos, args.registrations, shared=True),
    }
    print(json.dumps(results, indent=2))
    if args.max_growth_kib and results["growth_bytes"] > args.max_growth_kib * 1024:
        raise SystemExit("Retained allocation growth exceeded the specified limit")


if __name__ == "__main__":
    main()
