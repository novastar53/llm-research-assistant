"""Session worktrees. Git owns the inventory, the session ID determines the path."""

from __future__ import annotations

import argparse
import fcntl
import os
import re
from pathlib import Path
from typing import Any

from .errors import GitError, GitTimeoutError, InvalidArgumentError
from .git import _SAFE_ENV, Git, resolve_git_dir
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
    status = linked.run_checked(
        f"--work-tree={path}",
        *_CONFIG,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=normal",
    )
    return {**row, "dirty": bool(status)}


def _verify_directory(item: Session, identity: tuple[int, int]) -> None:
    if item.git_directory_id is not None and item.git_directory_id != identity:
        raise SessionConflict("saved Git directory changed; verify the repository and session")


def _create(item: Session, git: Git, path: Path, experiment: str, revision: str | None):
    repo = ResearchRepository(item.directory, use_replace_refs=False)
    _verify_directory(item, repo.git_directory_id)
    if not (item.git_directory_id or item.research.experiments or item.research.pinned_excerpts):
        raise SessionConflict(
            "older session has no repository identity or saved evidence; "
            "verify the repository and save a selection or start a new session"
        )
    item.research.resolve(repo)
    commit = repo.resolve_revision(experiment, commit=revision)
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
            raise SessionConflict(f"{branch} is already checked out at {row['path']}")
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
            return _inventory(Git(resolve_git_dir(directory)), root)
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
                return _create(item, git, path, args.experiment, args.revision)
        finally:
            os.close(fd)
    except OSError as exc:
        raise InvalidArgumentError(f"cannot access workspace: {exc}") from exc
