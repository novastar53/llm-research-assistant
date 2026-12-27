"""Bounded first-parent evidence checks. Never use timestamps to order changes."""

from __future__ import annotations

from itertools import pairwise

from .repository import MANIFEST_PATH, ResearchRepository
from .timeline import _owners

HISTORY_LIMIT = 128
BATCH = 16


def _changed_paths(repo: ResearchRepository, commits: list[str]):
    """Yield content changes, newest first, with no file bodies or commit subjects."""
    raw = repo._git.run_checked(
        "log",
        "--no-walk=unsorted",
        "--no-show-signature",
        "--no-notes",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--diff-merges=first-parent",
        "--raw",
        "--no-abbrev",
        "-z",
        "--format=%H",
        "--stdin",
        "--",
        MANIFEST_PATH,
        "experiment.md",
        "blog.md",
        "results/",
        input_bytes="".join(oid + "\n" for oid in commits).encode("ascii"),
    )
    fields = iter(raw.split(b"\0"))
    current = next(fields)
    while current:
        oid = current.decode("ascii")
        paths = set()
        manifest_added = False
        current = next(fields)
        while current.lstrip(b"\n").startswith(b":"):
            old_mode, new_mode, old, new, status = current.split()
            path = next(fields).decode("utf-8", "surrogateescape")
            if path == MANIFEST_PATH and status == b"A":
                manifest_added = True
            # An executable-bit change alone does not update a journal or result.
            if old != new or old_mode[1:4] != new_mode[:3]:
                paths.add(path)
            current = next(fields)
        yield oid, paths, manifest_added


def newer_results(
    repo: ResearchRepository, tip: str, experiment_id: str, results: set[str], documents: set[str]
) -> tuple[dict[str, str], bool]:
    """Return unchanged documents at the first live result change and a partial flag.

    Follow one experiment's continuous history. Each batch only needs to resolve
    ownership at transitions of experiment.json. A merge is compared to parent 1.
    """
    history = (
        repo._git.run_checked("rev-list", "--first-parent", f"--max-count={HISTORY_LIMIT + 1}", tip)
        .decode("ascii")
        .splitlines()
    )
    previous = dict(pairwise(history))
    for start in range(0, min(len(history), HISTORY_LIMIT), BATCH):
        batch = history[start : min(start + BATCH, HISTORY_LIMIT)]
        changes = list(_changed_paths(repo, batch))
        boundaries = [
            previous[oid]
            for oid, paths, added in changes
            if MANIFEST_PATH in paths and not added and oid in previous
        ]
        owners = _owners(repo, boundaries) if boundaries else {}
        for oid, paths, added in changes:
            documents = documents - paths
            if not documents:
                return {}, False
            if not results.isdisjoint(paths):
                return dict.fromkeys(sorted(documents), oid), False
            if added:
                return {}, False
            if MANIFEST_PATH in paths:
                owner = owners.get(previous.get(oid))
                if owner != experiment_id:
                    # A different experiment is a known boundary. A manifest
                    # that existed but could not be validated leaves a gap.
                    return {}, owner is None
    return {}, len(history) > HISTORY_LIMIT
