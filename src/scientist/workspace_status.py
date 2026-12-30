"""On-demand, read-only checkout summaries for the local Sessions panel."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Any

from .errors import ScientistError
from .git import Git, resolve_git_dir
from .repository import ResearchRepository
from .session_owner import ownership, workspace_warning
from .session_store import Session, SessionStore
from .workspaces import (
    _CONFIG,
    _identity,
    _inventory,
    _linked_checkout,
    _managed,
    _matches_legacy_target,
    _owners,
    _storage,
    _verified_repo,
)

Summary = dict[str, Any]
Scan = tuple[tuple[int, int], bool] | None
_ERRORS = (OSError, ScientistError, ValueError, RuntimeError, subprocess.TimeoutExpired)


def unavailable(message: str) -> Summary:
    # Failed validation must never produce a navigation target or a clean badge.
    return {"kind": "unknown", "dirty": None, "warning": message}


def _status(git: Git, path: Path, row: dict[str, Any]) -> bool | None:
    # Porcelain headers let us reject a branch switch between inventory and status.
    result = git.run(
        f"--work-tree={path}",
        *_CONFIG,
        "status",
        "--porcelain=v2",
        "--branch",
        "-z",
        "--no-ahead-behind",
        "--untracked-files=normal",
        "--ignore-submodules=none",
    )
    # Git can skip unreadable directories with a warning and still exit zero.
    # Never expose stderr, which may contain local paths.
    if result.returncode or result.stderr.strip():
        return None
    oid, _, rest = result.stdout.partition(b"\0")
    head, _, changes = rest.partition(b"\0")
    expected = row["branch"] or "(detached)"
    commit = row["commit"]
    if commit and not commit.strip("0"):
        commit = "(initial)"
    if oid != os.fsencode(f"# branch.oid {commit}") or head != os.fsencode(
        f"# branch.head {expected}"
    ):
        raise ValueError("checkout changed")
    while changes.startswith(b"# "):
        changes = changes.partition(b"\0")[2]
    return bool(changes)


def _checkout(
    store: SessionStore,
    item: Session,
    sessions: list[Session],
    root: Path,
    repo: Path,
    git: Git,
    rows: dict[str, dict[str, Any]],
    scanned: dict[Path, Scan],
) -> Summary:
    claim = item.existing_workspace
    managed = root / item.id
    if claim:
        path = Path(claim.path)
        if claim.storage == "session" and not _managed(path, root):
            return unavailable("Managed workspace moved outside session storage.")
        if path != managed and str(managed) in rows:
            return unavailable("Conflicting workspaces for this session.")
    elif str(managed) in rows or os.path.lexists(managed):
        path = managed
    else:
        path = repo
    row = rows.get(str(path))
    if not row or row["prunable"] or not path.is_dir() or path.resolve() != path:
        return unavailable("Checkout missing, moved or no longer registered.")
    if row["bare"] or not row["commit"]:
        return unavailable("Bare repository has no working directory.")
    if row["branch"]:
        row["branch"].encode("utf-8")  # Reject branch names that JSON cannot represent.
    if row["locked"] or row["initializing"]:
        return unavailable("Worktree is locked or still being prepared.")
    identity = _identity(path)
    if _conflict(store, item, sessions, path, root, identity):
        return unavailable("Checkout claimed by another session.")
    if claim:
        if identity != claim.directory_id:
            return unavailable("Workspace directory was replaced.")
        if row["branch"] != claim.branch:
            return unavailable("Workspace branch changed. Check the checkout before using it.")
        if claim.snapshot and claim.snapshot != row["commit"]:
            return unavailable("Detached snapshot changed commit.")
    elif path == managed:
        # Apply automatic launch's checks without binding the worktree on read.
        if not _matches_legacy_target(item, row):
            return unavailable("Workspace target unverified. Check the saved selection.")
        try:
            _verified_repo(item)
        except ScientistError:
            return unavailable("Workspace target unverified. Check the saved evidence.")
    if path != repo and row["primary"]:
        return unavailable("Workspace points to the primary checkout.")

    kind = "repository" if path == repo else "managed" if _managed(path, root) else "existing"
    if row["detached"] and path != repo:
        kind = "snapshot"
    if path not in scanned:
        scanned[path] = None
        linked = git if path == repo else _linked_checkout(git, path, row)
        dirty = _status(linked, path, row)
        if dirty is not None:
            scanned[path] = (identity, dirty)
    scan = scanned[path]
    if scan is None:
        return unavailable("Git status unknown. Check workspace permissions and refresh.")
    if scan[0] != identity or _identity(path) != identity:
        return unavailable("Cannot verify Git status. Refresh and try again.")
    # A stale link cannot silently open a newly assigned checkout. The token
    # identifies this snapshot only and never authorizes a filesystem path.
    token = hashlib.sha256(
        os.fsencode(repr((item.id, path, identity, row["branch"], row["commit"], kind)))
    ).hexdigest()
    return {
        "kind": kind,
        "branch": row["branch"],
        "commit": row["commit"],
        "dirty": scan[1],
        "path": str(path),
        "token": token,
        "alias": item.alias,
    }


def _conflict(store, item, sessions, path, root, identity) -> bool:
    # Include nested checkouts and original owners of pre-claim managed folders.
    return workspace_warning(store, item, path, sessions=sessions) is not None or any(
        owner.id != item.id for owner in _owners(sessions, path, root, identity)
    )


def workspace_summaries(
    store: SessionStore,
    repository: ResearchRepository,
    items: list[Session],
    sessions: list[Session],
) -> dict[str, Summary]:
    """One inventory per repository, one status per unique directory, no retained cache."""
    if not items:
        return {}
    try:
        root = _storage(store)
        repo = repository.path.resolve(strict=True)
        git = Git(resolve_git_dir(repo), timeout=5, use_replace_refs=False)
        identity = _identity(git.git_dir)
        if identity != repository.git_directory_id:
            raise ValueError("changed repository")
        rows = {r["path"]: r for r in _inventory(git, root)}
    except _ERRORS:
        return {item.id: unavailable("Repository unavailable or changed.") for item in items}

    results = {}
    scanned: dict[Path, Scan] = {}
    for item in items:
        if item.directory != str(repo) or item.git_directory_id != identity:
            results[item.id] = unavailable("Cannot verify the saved repository identity.")
            continue
        try:
            results[item.id] = _checkout(store, item, sessions, root, repo, git, rows, scanned)
        except _ERRORS:
            results[item.id] = unavailable(
                "Cannot verify checkout or Git status. Refresh and try again."
            )
    # A session may have closed or changed its claim during the Git reads.
    with store.locked():
        current = store.list(strict=True)
        latest = {item.id: item for item in current}
        for item in items:
            if item.id in latest and ownership(store, item)["state"] == "unknown":
                results[item.id] = unavailable("Cannot verify agent ownership.")
    for item in items:
        result = results[item.id]
        if latest.get(item.id) != item:
            results[item.id] = unavailable("Session changed. Refresh status.")
        elif "path" in result:
            path = Path(result["path"])
            try:
                scan = scanned[path]
                if not scan or _identity(path) != scan[0] or path.resolve() != path:
                    results[item.id] = unavailable("Workspace directory changed. Refresh status.")
                    continue
                if _conflict(store, item, current, path, root, scan[0]):
                    results[item.id] = unavailable("Checkout claimed by another session.")
            except _ERRORS:
                results[item.id] = unavailable("Checkout no longer available.")
    return results
