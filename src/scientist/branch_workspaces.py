"""On-demand canonical experiment/worktree inventory, derived from Git and sessions."""

from __future__ import annotations

import subprocess
from contextlib import suppress
from pathlib import Path
from typing import Any

from .errors import ScientistError
from .git import Git, resolve_git_dir
from .repository import ResearchRepository
from .session_owner import SessionConflict, ownership
from .session_store import SessionStore
from .workspace_activity import local_activity
from .workspaces import (
    _assess,
    _branch_claims,
    _configured_checkout,
    _identity,
    _inventory,
    _linked_checkout,
    _owners,
    _storage,
)


def branch_workspaces(
    store: SessionStore, repo: ResearchRepository, protected: tuple[Path, ...] = ()
) -> list[dict[str, Any]]:
    root = _storage(store)
    git = Git(resolve_git_dir(repo.path), timeout=10, use_replace_refs=False)
    if _identity(git.git_dir) != repo.git_directory_id:
        raise SessionConflict("Repository identity changed. Refresh worktrees.")
    with store.locked():
        sessions = store.list(strict=True)
        states = {item.id: ownership(store, item) for item in sessions}
    rows = _inventory(git, root)
    claims = _branch_claims(git, rows, sessions)
    by_branch: dict[str, list[dict]] = {}
    for row in rows:
        if row["branch"]:
            by_branch.setdefault(row["branch"], []).append(row)
    bound = {Path(item.directory) for item in sessions}
    activity = None
    result = []
    for node in repo.list_experiments():
        branch = node.branch
        matches = by_branch.get(branch, [])
        owners = {item.id: item for item in claims.get(branch, [])}
        for row in matches:
            path = Path(row["path"])
            identity = None
            with suppress(OSError):
                identity = _identity(path)
            owners.update((item.id, item) for item in _owners(sessions, path, root, identity))
        entry: dict[str, Any] = {
            "experiment": node.manifest.id,
            "title": node.manifest.title,
            "branch": branch,
            "commit": node.commit,
            "paths": [row["path"] for row in matches],
            "state": "not_created",
        }
        result.append(entry)
        if len(matches) > 1 or len(owners) > 1:
            entry.update(state="blocked", reason="Conflicting checkouts or session claims.")
            continue
        if owners:
            owner = next(iter(owners.values()))
            state = states[owner.id]["state"]
            entry["session"] = {
                **owner.info(),
                "ownership": states[owner.id],
            }
            claim = owner.existing_workspace
            if (
                len(matches) != 1
                or not claim
                or claim.path != matches[0]["path"]
                or claim.branch != branch
                or matches[0]["locked"]
                or matches[0]["prunable"]
                or matches[0]["commit"] != node.commit
                or state == "unknown"
            ):
                entry.update(state="blocked", reason="Saved reservation needs review.")
                continue
            try:
                path = Path(claim.path)
                if path.resolve() != path or _identity(path) != claim.directory_id:
                    raise ValueError("changed workspace")
                _linked_checkout(git, path, matches[0])
            except (OSError, ValueError, ScientistError, subprocess.TimeoutExpired):
                entry.update(state="blocked", reason="Cannot verify saved checkout.")
                continue
            if state == "detached":
                if _configured_checkout(path, protected):
                    entry.update(
                        state="blocked", reason="A configured repository uses this checkout."
                    )
                    continue
                if activity is None:
                    activity = local_activity()
                entry["activity"] = activity.status(path)
                if entry["activity"] == "in_use":
                    entry.update(state="blocked", reason="A local process is using this checkout.")
                    continue
            entry["state"] = "occupied" if state == "attached" else "reserved"
            continue
        if not matches:
            continue
        row = matches[0]
        try:
            if row["commit"] != node.commit:
                raise ValueError("branch changed")
            check = _assess(git, row, rows, root, bound, protected=protected)
            if check["blocked"]:
                entry.update(state="blocked", reason=check["blocked"])
                continue
            if activity is None:
                activity = local_activity()
            entry["activity"] = activity.status(Path(row["path"]))
            if entry["activity"] == "in_use":
                entry.update(state="blocked", reason="A local process is using this checkout.")
            else:
                entry.update(state="available", dirty=check["dirty"])
        except (OSError, ValueError, ScientistError, subprocess.TimeoutExpired):
            entry.update(state="blocked", reason="Cannot verify checkout. Refresh status.")
    # The inventory is a preview, not a reservation. Discard a changed session snapshot.
    with store.locked():
        current = store.list(strict=True)
        if current != sessions or any(
            ownership(store, item) != states[item.id] for item in current
        ):
            raise SessionConflict("Session ownership changed during the scan. Refresh worktrees.")
    if _inventory(git, root) != rows:
        raise SessionConflict("Git worktrees changed during the scan. Refresh worktrees.")
    return sorted(result, key=lambda entry: entry["experiment"])
