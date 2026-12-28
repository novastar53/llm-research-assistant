# Git read benchmarks

Run from the project root with the development environment available.

```sh
uv run python benchmarks/git_reads/benchmark.py --nodes 100 --history 100 --repeat 5
```

Each invocation creates and removes a temporary bare SHA-1 repository.
The default fixture has 100 experiment refs, 99 scientific parent links in
a binary tree and 100 snapshots on the final leaf. Git history is independent
of the scientific links. Consecutive leaf snapshots share a manifest, as
when a result changes without a metadata edit. Commit dates and identities
are fixed. Use at least two nodes and one history entry.

| Case | Repository operation |
| --- | --- |
| `heads` | Read the experiment refs and their captured object IDs. |
| `graph` | Discover and validate all nodes and links with parents pinned at their current tips. |
| `history` | List snapshots for the final leaf in Git date order. |
| `files_at_tip` | List files using the explicit commit ID of the leaf tip. |
| `historical_graph` | Advance the root by a commit and validate the graph again. The children retain the original parent pin. |

## Comparing revisions

Use the same Python environment, Git executable, machine, fixture and script
for both runs. Given a second checkout in `$BASE`, the following commands
also work when the baseline predates this benchmark.

```sh
PYTHONPATH="$BASE/src" uv run python benchmarks/git_reads/benchmark.py > before.json
PYTHONPATH="$PWD/src" uv run python benchmarks/git_reads/benchmark.py > after.json
python - <<'PY'
import json
from pathlib import Path

old, new = (json.loads(Path(p).read_text()) for p in ("before.json", "after.json"))
assert old["settings"] == new["settings"]
for case, a in old["results"].items():
    b = new["results"][case]
    assert a["result_sha256"] == b["result_sha256"], case
    print(case, "median ms", a["median_ms"], "->", b["median_ms"],
          "Git processes", a["git_processes"], "->", b["git_processes"])
PY
```

## Reading the measurements

- Each case has one untimed warmup, then `--repeat` timed calls. The JSON
  contains all samples, the median and the last timed call's Git process
  counts by command. Result hashing happens outside the timed section.
- `python_peak_bytes` comes from a separate call with `tracemalloc`. It
  measures peak traced Python allocations during that call. Git child
  processes, total resident memory and browser memory are outside its scope.
- Each digest covers the complete JSON result, including ordering, commit
  IDs and historical parent pins. Comparing digests checks the fixture's
  output. Run the repository tests as well for invalid data and error handling.
- Times cover repository methods only. Fixture creation, opening the
  repository, HTTP, CLI startup, rendering and agent latency are excluded.
  The benchmark does not flush filesystem caches. Avoid concurrent workloads.
- CI runs a small fixture and checks process ceilings. Wall-clock timings
  vary across machines. The process ceilings allow both the current Git
  protocol and the compatibility path for versions without `%(objectmode)`.

## Scaling and limits

Metadata is grouped in batches of 256 commits. Each batch reads each
distinct valid manifest blob once. Body reads are grouped at 1 MiB of
declared object data and retain the 256 KiB per-manifest limit. On older
Git, the adapter reads bounded root trees to recover file modes and uses
`ls-tree` for oversized trees. It never follows a manifest symlink.

No validation cache survives the request. Historical reachability still
requires one `merge-base --is-ancestor` call per distinct historical
parent ID and pin. Repositories with many distinct old pins, large trees
or frequently changing manifests can cost more than the default fixture.
