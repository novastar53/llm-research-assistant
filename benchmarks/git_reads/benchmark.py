"""Repeatable repository read benchmarks on disposable Git objects, without a server."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import statistics
import subprocess
import tempfile
import time
import tracemalloc
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

from scientist.repository import ResearchRepository


class Fixture:
    """A binary tree of scientific links, with unrelated Git roots per experiment."""

    def __init__(self, path: Path, nodes: int, history: int) -> None:
        self.path = path
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        for role in ("AUTHOR", "COMMITTER"):
            self.env[f"GIT_{role}_NAME"] = "Benchmark"
            self.env[f"GIT_{role}_EMAIL"] = "benchmark@example.invalid"
            self.env[f"GIT_{role}_DATE"] = "2025-01-01T00:00:00Z"
        self.git("init", "--bare", "--object-format=sha1", "--initial-branch=main", "--template=")
        self.tips: dict[str, str] = {}
        self.trees: dict[str, str] = {}
        for i in range(nodes):
            name = f"exp-{i}"
            parent = f"exp-{(i - 1) // 2}"
            parents = []
            if i:
                parents.append(
                    {"id": parent, "commit": self.tips[parent], "relationship": "extends"}
                )
            data = {"id": name, "title": f"Study {i}", "description": "", "parents": parents}
            blob = self.git("hash-object", "-w", "--stdin", data=json.dumps(data))
            self.trees[name] = self.git("mktree", data=f"100644 blob {blob}\texperiment.json\n")
            self.advance(name)
        self.leaf = name
        for _ in range(history - 1):
            self.advance(self.leaf)

    def git(self, *args: str, data: str = "") -> str:
        result = subprocess.run(
            ["git", "-C", str(self.path), *args],
            env=self.env,
            input=data,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        return result.stdout.strip()

    def advance(self, name: str) -> None:
        parents = ["-p", self.tips[name]] if name in self.tips else []
        oid = self.git("commit-tree", self.trees[name], *parents, "-m", f"Snapshot {name}")
        self.git("update-ref", f"refs/heads/experiments/{name}", oid)
        self.tips[name] = oid


def measure(
    repo: ResearchRepository, read: Callable, repeat: int, *, prepare: Callable | None = None
) -> dict:
    calls: Counter[str] = Counter()
    run = repo._git.run

    def counted(command, *args, **kwargs):
        calls[command] += 1
        return run(command, *args, **kwargs)

    def digest(value):
        raw = json.dumps(value, default=lambda model: model.model_dump(mode="json"), sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()

    if prepare:
        prepare()
    expected = digest(read())  # Unmeasured warmup. Hashing stays outside timed sections.
    times = []
    with patch.object(repo._git, "run", counted):
        for _ in range(repeat):
            if prepare:
                prepare()
            calls.clear()
            start = time.perf_counter()
            result = read()
            times.append(round((time.perf_counter() - start) * 1000, 3))
            if digest(result) != expected:
                raise RuntimeError("inconsistent results between samples")
            del result

    if prepare:
        prepare()
    tracemalloc.start()
    try:
        result = read()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    if digest(result) != expected:
        raise RuntimeError("inconsistent result in allocation sample")
    return {
        "median_ms": statistics.median(times),
        "samples_ms": times,
        "git_processes": sum(calls.values()),
        "git_commands": dict(calls),
        "python_peak_bytes": peak,
        "result_sha256": expected,
    }


def incremental_cases(fixture: Fixture, repeat: int) -> dict:
    """Compare the same ref views with and without Explorer snapshot reuse."""
    from scientist.graph_cache import GraphCache

    full = ResearchRepository(fixture.path)
    cached = ResearchRepository(fixture.path, graph_cache=GraphCache())

    def load(repo: ResearchRepository) -> dict:
        graph = repo.get_graph()
        return {"graph": graph, "dates": repo.commit_dates(graph)}

    def scenario(name: str | None) -> dict:
        prepare = None
        if name:
            ref = f"refs/heads/experiments/{name}"
            original = fixture.tips[name]
            fixture.advance(name)
            updated = fixture.tips[name]

            def prepare():
                # Replay the same change before each sample, outside the timed call.
                fixture.git("update-ref", ref, original)
                load(cached)
                fixture.git("update-ref", ref, updated)

        baseline = measure(full, lambda: load(full), repeat)
        incremental = measure(cached, lambda: load(cached), repeat, prepare=prepare)
        if baseline["result_sha256"] != incremental["result_sha256"]:
            raise RuntimeError("incremental graph differs from a full rebuild")
        return {"full": baseline, "incremental": incremental}

    return {
        "unchanged": scenario(None),
        "leaf_advance": scenario(fixture.leaf),
        "parent_advance": scenario("exp-0"),
    }


def positive(value: str) -> int:
    if int(value) < 1:
        raise argparse.ArgumentTypeError("expected a positive count")
    return int(value)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nodes", type=positive, default=100)
    parser.add_argument("--history", type=positive, default=100)
    parser.add_argument("--repeat", type=positive, default=5)
    parser.add_argument(
        "--incremental", action="store_true", help="compare Explorer refreshes with full rebuilds"
    )
    args = parser.parse_args()
    if args.nodes < 2:
        parser.error("the historical parent workload requires at least two experiments")
    with tempfile.TemporaryDirectory() as tmp:
        fixture = Fixture(Path(tmp), args.nodes, args.history)
        repo = ResearchRepository(fixture.path)
        cases = {
            "heads": repo.experiment_heads,
            "graph": repo.get_graph,
            "history": lambda: repo.list_commits(fixture.leaf),
            "files_at_tip": lambda: repo.list_files(
                fixture.leaf, commit=fixture.tips[fixture.leaf]
            ),
        }
        results = {name: measure(repo, read, args.repeat) for name, read in cases.items()}
        fixture.advance("exp-0")
        results["historical_graph"] = measure(repo, repo.get_graph, args.repeat)
        comparisons = incremental_cases(fixture, args.repeat) if args.incremental else None
        print(
            json.dumps(
                {
                    "settings": {k: v for k, v in vars(args).items() if k != "incremental"},
                    **({"refresh": comparisons} if comparisons else {}),
                    "git": fixture.git("version"),
                    "python": platform.python_version(),
                    "platform": platform.platform(),
                    "results": results,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
