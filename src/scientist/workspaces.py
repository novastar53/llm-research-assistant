"""Session worktrees. Git owns the inventory, the session ID determines the path."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from .errors import GitError, GitTimeoutError, InvalidArgumentError, ScientistError
from .git import _SAFE_ENV, Git, resolve_git_dir
from .models import ID_PATTERN
from .repository import ResearchRepository
from .session_cli import session_id, verify_alias
from .session_owner import SessionConflict, require_workspace_access
from .session_store import Session, SessionStore

# A checkout must never inherit a caller's alternative index or working tree.
_REDIRECT = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY")
_CONFIG = (
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "submodule.recurse=false",
)


def _inventory(git: Git, root: Path) -> list[dict[str, Any]]:
    """Read registrations, including missing/locked worktrees, without scanning files."""
    rows = []
    data = git.run_checked("worktree", "list", "--porcelain", "-z")
    for block in data.split(b"\0\0"):
        if not block:
            continue
        fields = {}
        for line in block.split(b"\0"):
            key, _, value = line.partition(b" ")
            fields[key] = os.fsdecode(value)
        if not fields.get(b"worktree"):
            raise GitError("unexpected Git worktree listing")
        path = Path(fields[b"worktree"])
        managed = path.parent == root and bool(re.fullmatch("[0-9a-f]{32}", path.name))
        rows.append(
            {
                "path": str(path),
                "primary": not rows,
                "bare": b"bare" in fields,
                "branch": fields[b"branch"].removeprefix("refs/heads/")
                if b"branch" in fields
                else None,
                "commit": fields.get(b"HEAD"),
                "detached": b"detached" in fields,
                "locked": b"locked" in fields,
                "initializing": fields.get(b"locked") == "initializing",
                "prunable": b"prunable" in fields,
                "session_id": path.name if managed else None,
            }
        )
    return rows


def _common(git: Git) -> Path:
    raw = git.run_checked("rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(os.fsdecode(raw.removesuffix(b"\n"))).resolve(strict=True)


def _inspect(git: Git, path: Path, rows: list[dict[str, Any]]) -> dict[str, Any]:
    row = next((r for r in rows if r["path"] == str(path)), None)
    if row is None:
        if os.path.lexists(path):
            raise SessionConflict("unregistered workspace path exists; inspect it manually")
        raise InvalidArgumentError("no workspace for this session")
    if row["initializing"]:
        raise SessionConflict(
            f"Git is still initializing {path}. Wait for checkout to finish. "
            "If interrupted, inspect git worktree list --porcelain and preserve any edits "
            "before manual recovery."
        )
    linked = _linked_checkout(git, path, row)
    status = linked.run_checked(
        f"--work-tree={path}",
        *_CONFIG,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=normal",
    )
    return {**row, "dirty": bool(status)}


def _linked_checkout(git: Git, path: Path, row: dict[str, Any]) -> Git:
    marker = path / ".git"
    if (
        row["primary"]
        or row["prunable"]
        or path.is_symlink()
        or marker.is_symlink()
        or not marker.is_file()
    ):
        raise SessionConflict("workspace is missing or invalid; inspect Git worktrees")
    linked = Git(resolve_git_dir(path), use_replace_refs=False)
    common = _common(git)
    if _common(linked) != common or linked.git_dir.parent != common / "worktrees":
        raise SessionConflict("workspace no longer matches its Git registration")
    # Git can store either absolute or relative links in both directions.
    back = (linked.git_dir / "gitdir").read_bytes().removesuffix(b"\n")
    if (linked.git_dir / os.fsdecode(back)).resolve() != marker:
        raise SessionConflict("workspace no longer matches its Git registration")
    if not (linked.git_dir / "index").is_file():
        raise SessionConflict(f"missing Git index at {path}; inspect the incomplete checkout")
    return linked


def _verify_directory(item: Session, identity: tuple[int, int]) -> None:
    if item.git_directory_id is not None and item.git_directory_id != identity:
        raise SessionConflict("saved Git directory changed; verify the repository and session")


def _target_commit(item: Session, experiment: str, revision: str | None) -> str:
    repo = ResearchRepository(item.directory, use_replace_refs=False)
    _verify_directory(item, repo.git_directory_id)
    if not (item.git_directory_id or item.research.experiments or item.research.pinned_excerpts):
        raise SessionConflict(
            "older session has no repository identity or saved evidence; "
            "verify the repository and save a selection or start a new session"
        )
    item.research.resolve(repo)
    return repo.resolve_revision(experiment, commit=revision)


def _create(item: Session, git: Git, path: Path, experiment: str, revision: str | None):
    commit = _target_commit(item, experiment, revision)
    branch = None if revision else f"experiments/{experiment}"
    rows = _inventory(git, path.parent)
    if any(r["path"] == str(path) for r in rows):
        current = _inspect(git, path, rows)
        if current["branch"] != branch or current["commit"] != commit:
            raise SessionConflict("session already has a different workspace; use another session")
        return {**current, "created": False}
    if os.path.lexists(path):
        raise SessionConflict("workspace path already exists; refusing to overwrite it")
    for row in rows:
        if path.is_relative_to(row["path"]):
            raise InvalidArgumentError("workspace storage must be outside existing checkouts")
        if branch and row["branch"] == branch:
            raise SessionConflict(
                f"{branch} is already checked out at {row['path']}. "
                "Check workspace list --audit. Do not substitute a detached revision."
            )
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = [str(path), branch] if branch else ["--detach", str(path), commit]
    try:
        git.run_checked(*_CONFIG, "worktree", "add", "--no-guess-remote", *target)
    except GitTimeoutError as exc:
        raise GitTimeoutError(
            f"Checkout timed out at {path}. Check git worktree list --porcelain "
            "and preserve any partial files before recovery.",
            command=exc.command,
        ) from exc
    current = _inspect(git, path, _inventory(git, path.parent))
    if current["branch"] != branch or current["commit"] != commit:
        raise SessionConflict(f"target changed during checkout; inspect preserved workspace {path}")
    return {**current, "created": True}


def _assess(
    git: Git, row: dict[str, Any], rows: list[dict[str, Any]], root: Path, bound: set[Path]
) -> dict[str, Any]:
    """Candidate screening only. A preview also verifies the session and manifest."""
    path = Path(row["path"])
    branch = row["branch"] or ""
    if row["primary"]:
        return {"blocked": "primary checkout"}
    if path.is_relative_to(root) or row["session_id"]:
        return {"blocked": "managed workspace"}
    if row["locked"] or row["prunable"] or not path.is_dir():
        return {"blocked": "locked, missing or prunable worktree"}
    if not branch.startswith("experiments/") or not ID_PATTERN.fullmatch(branch.split("/", 1)[1]):
        return {"blocked": "not an experiment branch"}
    if path.resolve() != path:
        return {"blocked": "non-canonical checkout path"}
    if any(folder.is_relative_to(path) for folder in bound):
        return {"blocked": "saved session uses this checkout as its repository"}
    if root.is_relative_to(path) or any(
        other is not row and Path(other["path"]).is_relative_to(path) for other in rows
    ):
        return {"blocked": "contains workspace storage or another checkout"}
    if sum(other["branch"] == branch for other in rows) != 1:
        return {"blocked": "branch has multiple checkouts"}

    linked = _linked_checkout(git, path, row)
    for marker in (
        "index.lock",
        "MERGE_HEAD",
        "REVERT_HEAD",
        "CHERRY_PICK_HEAD",
        "BISECT_START",
        "rebase-apply",
        "rebase-merge",
        "sequencer",
    ):
        if os.path.lexists(linked.git_dir / marker):
            return {"blocked": "Git operation in progress"}
    status = linked.run_checked(
        f"--work-tree={path}",
        *_CONFIG,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--ignored=matching",
        "--ignore-submodules=none",
    )
    # Never discard noise. Move these files with their checkout. Ignored directories
    # are opaque and may contain expensive results, so require manual review.
    counts = {"metadata": 0, "bytecode": 0, "other_untracked": 0, "ignored": 0, "tracked": 0}
    records = iter(status.split(b"\0"))
    for record in records:
        if not record:
            continue
        code, filename = record[:2], record[3:]
        if code not in (b"??", b"!!"):
            counts["tracked"] += 1
            if b"R" in code or b"C" in code:
                next(records, None)
        elif filename.split(b"/")[-1] == b".DS_Store":
            counts["metadata"] += 1
        elif filename.endswith(b".pyc"):
            counts["bytecode"] += 1
        else:
            counts["ignored" if code == b"!!" else "other_untracked"] += 1
    reason = None
    if counts["tracked"] or counts["other_untracked"] or counts["ignored"]:
        reason = "review tracked, untracked or ignored files"
    return {
        "blocked": reason,
        "counts": counts,
        "status_sha256": hashlib.sha256(status).hexdigest(),
    }


def _audit(git: Git, rows: list[dict[str, Any]], root: Path, store: SessionStore):
    bound = {Path(session.directory) for session in store.list()}
    report = []
    for row in rows:
        try:
            check = _assess(git, row, rows, root, bound)
        except (ScientistError, OSError) as exc:
            check = {"blocked": str(exc)}
        report.append({**row, "migration": check})
    return report


def _migrate(
    item: Session, git: Git, path: Path, store: SessionStore, experiment: str, approve: str | None
):
    """Move one linked checkout with Git. Never detach, copy, discard or force."""
    commit = _target_commit(item, experiment, None)
    branch = f"experiments/{experiment}"
    rows = _inventory(git, path.parent)
    if os.path.lexists(path) or any(str(path) == row["path"] for row in rows):
        raise SessionConflict("session workspace already exists; use an empty session")
    if any(path.is_relative_to(row["path"]) for row in rows):
        raise InvalidArgumentError("workspace storage must be outside existing checkouts")
    matches = [row for row in rows if row["branch"] == branch]
    if len(matches) != 1 or matches[0]["commit"] != commit:
        raise SessionConflict(f"expected one checkout at the current tip of {branch}")
    row = matches[0]
    source = Path(row["path"])
    check = _assess(git, row, rows, path.parent, {Path(s.directory) for s in store.list()})
    if check["blocked"]:
        raise SessionConflict(f"cannot migrate {source}: {check['blocked']}")
    if Path.cwd().is_relative_to(source):
        raise SessionConflict("run migration outside the source checkout")
    info = source.stat()
    plan = {
        "action": "git worktree move",
        "session_id": item.id,
        "revision": item.revision,
        "repository": item.directory,
        "branch": branch,
        "commit": commit,
        "source": str(source),
        "destination": str(path),
        "source_identity": [info.st_dev, info.st_ino],
        "audit": check,
    }
    digest = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
    if approve is None:
        return {
            "plan": plan,
            "plan_sha256": digest,
            "moved": False,
            "warning": "Confirm the old path is idle and no tools rely on it before approval.",
        }
    if approve != digest:
        raise SessionConflict("migration plan changed or approval mismatch; preview again")
    with store.locked():
        if store.read(item.id) != item:
            raise SessionConflict("session changed; preview again")
        require_workspace_access(store, item)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.stat().st_dev != info.st_dev:
        raise SessionConflict("worktree move requires the same filesystem")
    if path.parent.is_symlink() or os.path.lexists(path):
        raise SessionConflict("workspace destination changed; preview again")
    git.run_checked(*_CONFIG, "worktree", "move", "--", str(source), str(path))
    current = _inspect(git, path, _inventory(git, path.parent))
    if current["branch"] != branch or current["commit"] != commit:
        raise SessionConflict(f"checkout changed during move; inspect preserved workspace {path}")
    return {**current, "moved": True, "previous_path": str(source)}


def _session_repo(item: Session, config: Path | None) -> Git:
    if item.alias is not None:
        verify_alias(item.alias, item.directory, config)
    directory = Path(item.directory)
    if directory.resolve() != directory or not directory.is_dir():
        raise InvalidArgumentError("saved research repository is unavailable")
    git = Git(resolve_git_dir(directory), use_replace_refs=False)
    # Git's normal upward search can otherwise find an unrelated enclosing repo
    # after a checkout has been moved or its .git metadata has disappeared.
    if not (directory / ".git").exists() and git.git_dir != directory:
        raise InvalidArgumentError("saved research repository is not a Git root")
    return git


def workspace_command(args: argparse.Namespace) -> Any:
    from .cli import _target

    if any(k in _SAFE_ENV or k in os.environ for k in _REDIRECT):
        raise InvalidArgumentError(
            "unset Git repository and index overrides before workspace commands"
        )
    store = SessionStore()
    try:
        root = store.root.parent.resolve() / "workspaces"
        if root.is_symlink():
            raise InvalidArgumentError("workspace storage cannot be a symlink")
        if args.action == "list":
            directory, _ = _target(args)
            git = Git(resolve_git_dir(directory), use_replace_refs=False)
            rows = _inventory(git, root)
            if args.audit:
                return _audit(git, rows, root, store)
            return rows
        if args.repo is not None:
            raise InvalidArgumentError("a session already identifies its repository")
        key = session_id(args)
        if key is None:
            raise InvalidArgumentError("specify --session or set SCIENTIST_SESSION")
        item = store.read(key)
        git = _session_repo(item, args.repos)
        path = root / key
        if args.action == "inspect":
            info = git.git_dir.stat()
            _verify_directory(item, (info.st_dev, info.st_ino))
            return _inspect(git, path, _inventory(git, root))
        # Serialize competing Scientist checkouts even across different sessions.
        # Git itself checks occupied branches too. Never force, switch or prune.
        fd = os.open(_common(git), os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with store.workspace_guard(key):
                with store.locked():
                    if store.read(key) != item:
                        raise SessionConflict("session changed; retry workspace creation")
                    require_workspace_access(store, item)
                if args.action == "migrate":
                    return _migrate(item, git, path, store, args.experiment, args.approve)
                return _create(item, git, path, args.experiment, args.revision)
        finally:
            os.close(fd)
    except OSError as exc:
        raise InvalidArgumentError(f"cannot access workspace: {exc}") from exc
