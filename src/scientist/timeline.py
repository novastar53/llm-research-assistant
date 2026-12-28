"""Read-only, commit-pinned activity across local experiment branches."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from io import BytesIO
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .errors import GitError, InvalidArgumentError, ManifestError, RefConflictError
from .models import ID_PATTERN, ExperimentManifest
from .recent import RepositoryReads
from .repository import MANIFEST_PATH, MAX_MANIFEST_BYTES, ResearchRepository
from .secret_paths import is_secret_path

MAX_HISTORY = 20_000
BATCH = 25
MAX_BATCHES = 4
MAX_PATHS = 60
ACTIVITY = {
    MANIFEST_PATH: "metadata",
    "experiment.md": "journal",
    "blog.md": "blog",
    "references.md": "references",
}


class TimelineQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    experiments: list[Annotated[str, Field(pattern=ID_PATTERN.pattern)]] | None = Field(
        default=None, max_length=10_000
    )
    start: date | None = None
    end: date | None = None
    activity: (
        Literal[
            "introduced",
            "metadata",
            "journal",
            "blog",
            "references",
            "results",
            "code",
            "merge",
            "other",
            "boundary",
        ]
        | None
    ) = None
    cursor: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}:[0-9]{1,5}$")
    limit: int = Field(default=25, ge=1, le=50)


def _category(path: str) -> str:
    if path.startswith("results/"):
        return "results"
    if path.startswith("papers/"):
        return "references"
    if path.lower().endswith((".py", ".ipynb", ".jl", ".r", ".rs", ".js", ".ts", ".sh", ".cpp")):
        return "code"
    return ACTIVITY.get(path, "other")


# The index contains only commit IDs, timestamps, parents and a branch membership bitset.
# Retain at most one scoped walk, never a persistent registry or any artifact contents.
def _walk(repo: ResearchRepository, heads: tuple[tuple[str, str], ...]):
    if not heads:
        return [], False
    reach: dict[str, int] = {}
    for i, (_, tip) in enumerate(heads):
        reach[tip] = reach.get(tip, 0) | (1 << i)
    data = repo._git.run_checked(
        "rev-list",
        "--timestamp",
        "--parents",
        "--date-order",
        f"--max-count={MAX_HISTORY + 1}",
        "--stdin",
        input_bytes="".join(tip + "\n" for tip in reach).encode("ascii"),
    )
    rows = []
    # --date-order visits children before parents, even for skewed commit clocks.
    for line in data.decode("ascii").splitlines():
        timestamp, oid, *parents = line.split()
        mask = reach.pop(oid, 0)
        for parent in parents:
            reach[parent] = reach.get(parent, 0) | mask
        rows.append((int(timestamp), oid, parents, mask))
    # Keep children before parents for ties within the same second.
    rows.sort(key=lambda row: row[0], reverse=True)
    return rows[:MAX_HISTORY], len(rows) > MAX_HISTORY


walk_cache = RepositoryReads(1)
_cached_walk = walk_cache.memoize(_walk)


def _owners(repo: ResearchRepository, commits: list[str]) -> dict[str, str]:
    """Validate each distinct manifest once per batch. Never follow a symlink."""
    refs = "".join(f"{oid}:{MANIFEST_PATH}\n" for oid in commits)
    check = repo._git.run(
        "cat-file",
        "--batch-check=%(objectname) %(objecttype) %(objectsize) %(objectmode)",
        input_bytes=refs.encode("ascii"),
    )
    if check.returncode:
        # Git before objectmode support still has the normal strict per-revision reader.
        if b"objectmode" not in check.stderr:
            raise GitError("could not inspect timeline manifests")
        owners = {}
        for oid in commits:
            try:
                owners[oid] = repo._load_manifest(oid, "timeline").id
            except ManifestError:
                continue
        return owners

    blobs = {}
    for oid, meta in zip(commits, check.stdout.splitlines(), strict=True):
        fields = meta.split()
        if (
            len(fields) == 4
            and fields[1] == b"blob"
            and fields[3] in {b"100644", b"100755"}
            and int(fields[2]) <= MAX_MANIFEST_BYTES
        ):
            blobs[oid] = fields[0]
    if not blobs:
        return {}
    unique = dict.fromkeys(blobs.values())
    stream = BytesIO(
        repo._git.run_checked(
            "cat-file",
            "--batch",
            input_bytes=b"".join(blob + b"\n" for blob in unique),
        )
    )
    ids = {}
    for blob in unique:
        actual, kind, size = stream.readline().split()
        raw = stream.read(int(size))
        if actual != blob or kind != b"blob" or stream.read(1) != b"\n":
            raise GitError("unexpected manifest in timeline batch")
        try:
            ids[blob] = ExperimentManifest.model_validate(json.loads(raw.decode("utf-8"))).id
        except (ValueError, RecursionError):
            continue
    return {oid: ids[blob] for oid, blob in blobs.items() if blob in ids}


def _changes(repo: ResearchRepository, commits: list[str]):
    """Read subjects and first-parent file statuses only, never patches or file bodies."""
    if not commits:
        return
    data = repo._git.run_checked(
        "log",
        "--no-walk=unsorted",
        "--no-show-signature",
        "--no-color",
        "--no-notes",
        "--root",
        "--diff-merges=first-parent",
        "--no-ext-diff",
        "--no-renames",
        "--raw",
        "--no-abbrev",
        "--format=%H%x00%s",
        "-z",
        "--stdin",
        input_bytes="".join(oid + "\n" for oid in commits).encode("ascii"),
    )
    # Raw file records are NUL-delimited pairs. Paths may contain tabs and newlines.
    fields = iter(data.split(b"\0"))
    current = next(fields)
    for commit in commits:
        if current != commit.encode():
            raise GitError("unexpected commit in timeline batch")
        subject = next(fields).decode("utf-8", "replace")[:300]
        current = next(fields)
        paths = []
        activities = set()
        omitted = 0
        manifest_added = False
        while current.lstrip(b"\n").startswith(b":"):
            _, mode, _, _, status = current.split()
            name = next(fields)
            current = next(fields)
            try:
                path = name.decode("utf-8")
            except UnicodeDecodeError:
                omitted += 1
                continue
            if is_secret_path(path) or len(path) > 1024 or "\\" in path:
                omitted += 1
                continue
            if path == MANIFEST_PATH and status == b"A":
                manifest_added = True
            activities.add(_category(path))
            if len(paths) >= MAX_PATHS:
                omitted += 1
                continue
            paths.append(
                {
                    "path": path,
                    "status": status.decode("ascii"),
                    "readable": mode in {b"100644", b"100755"},
                }
            )
        yield subject, activities, paths, omitted, manifest_added


@dataclass(frozen=True)
class _Candidate:
    offset: int
    instant: datetime
    oid: str
    parents: list[str]
    mask: int


def timeline(repo: ResearchRepository, query: TimelineQuery) -> dict[str, Any]:
    if query.start and query.end and query.start > query.end:
        raise InvalidArgumentError("start must be on or before end")
    tips = repo.experiment_heads()
    scope = set(tips if query.experiments is None else query.experiments)
    if not scope <= tips.keys():
        raise RefConflictError("Experiment branches changed. Refresh the Explorer.")
    heads = tuple((key, tips[key]) for key in sorted(scope))
    # A shallow clone can gain ancestors without changing any head ID.
    shallow = repo._git.run_checked("rev-parse", "--is-shallow-repository").strip() == b"true"
    rows, incomplete = (_walk if shallow else _cached_walk)(repo, heads)
    boundaries = [oid for _, oid, parents, _ in rows if not parents] if shallow else None
    fingerprint = hashlib.sha256(
        json.dumps(
            [str(repo.path), heads, boundaries, query.start, query.end, query.activity], default=str
        ).encode()
    ).hexdigest()
    offset = 0
    if query.cursor:
        token, index = query.cursor.split(":")
        if token != fingerprint:
            raise RefConflictError("Timeline changed. Reload the timeline to start a new snapshot.")
        offset = int(index)
    bits = {key: 1 << i for i, (key, _) in enumerate(heads)}
    events = []
    scanned = 0
    while offset < len(rows) and scanned < BATCH * MAX_BATCHES and len(events) < query.limit:
        batch = []
        while offset < len(rows) and len(batch) < BATCH:
            timestamp, oid, parents, mask = rows[offset]
            try:
                instant = datetime.fromtimestamp(timestamp, UTC)
            except (OverflowError, OSError, ValueError):
                incomplete = True
                offset += 1
                continue
            if query.end and instant.date() > query.end:
                offset += 1
                continue
            if query.start and instant.date() < query.start:
                offset = len(rows)
                break
            batch.append(_Candidate(offset, instant, oid, parents, mask))
            offset += 1
        if not batch:
            break
        scanned += len(batch)
        commits = dict.fromkeys(oid for row in batch for oid in [row.oid, *row.parents[:1]])
        owners = _owners(repo, list(commits))
        # A child inherits its parent's Git history. Attribute each commit only
        # to the branch named by its manifest, and only if reachable there.
        valid = [row for row in batch if row.mask & bits.get(owners.get(row.oid, ""), 0)]
        changes = _changes(repo, [row.oid for row in valid])
        for row, (subject, activities, paths, omitted, added) in zip(valid, changes, strict=True):
            owner = owners[row.oid]
            parents = row.parents
            if shallow and not parents:
                # Git would show the entire checkout as newly added at the cutoff.
                activities, paths, omitted = {"boundary"}, [], 0
            elif len(parents) > 1:
                activities.add("merge")
            elif added or (parents and parents[0] in owners and owners[parents[0]] != owner):
                activities.add("introduced")
            if not activities:
                activities.add("other")
            if query.activity and query.activity not in activities:
                continue
            events.append(
                {
                    "experiment_id": owner,
                    "commit": row.oid,
                    "is_tip": row.oid == tips[owner],
                    "committed_at": row.instant.isoformat(),
                    "subject": subject,
                    "activities": sorted(activities),
                    "changes": paths,
                    "omitted": omitted,
                }
            )
            if len(events) == query.limit:
                offset = row.offset + 1
                break
    return {
        "events": events,
        "next_cursor": f"{fingerprint}:{offset}" if offset < len(rows) else None,
        "incomplete": incomplete or shallow,
    }
