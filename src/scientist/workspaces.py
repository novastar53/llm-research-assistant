"""Session worktrees. Reuse eligible linked checkouts and isolate new worktrees."""

from __future__ import annotations

import argparse
import fcntl
import os
import re
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from .errors import GitError, GitTimeoutError, InvalidArgumentError, ScientistError
from .git import _SAFE_ENV, Git, resolve_git_dir
from .models import ID_PATTERN
from .repository import ResearchRepository
from .session_cli import session_id, verify_alias
from .session_owner import SessionConflict, require_workspace_access, workspace_warning
from .session_store import ExistingWorkspace, Session, SessionStore
from .workspace_activity import local_activity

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


class CheckoutConflict(SessionConflict):
    """A requested branch cannot be reserved. The user can still review evidence."""


def _managed(path: Path, root: Path) -> bool:
    return path.parent == root and bool(re.fullmatch("[0-9a-f]{32}", path.name))


def _owners(sessions: list[Session], path: Path, root: Path, identity: tuple[int, int] | None):
    """A managed folder keeps its original name across ownership changes.

    Reserve it for the original session while that session exists, even for
    older checkouts without a saved claim. A closed ID alone owns nothing.
    """
    original_id = path.name if _managed(path, root) else None
    for session in sessions:
        claim = session.existing_workspace
        if (claim and claim.matches(path, identity)) or session.id == original_id:
            yield session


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
        managed = _managed(path, root)
        rows.append(
            {
                "path": str(path),
                "primary": not rows,
                "storage": "session" if managed else None,
                "bare": b"bare" in fields,
                "branch": fields[b"branch"].removeprefix("refs/heads/")
                if b"branch" in fields
                else None,
                "commit": fields.get(b"HEAD"),
                "detached": b"detached" in fields,
                "locked": b"locked" in fields,
                "initializing": fields.get(b"locked") == "initializing",
                "prunable": b"prunable" in fields,
                "session_id": None,
            }
        )
    return rows


def _common(git: Git) -> Path:
    raw = git.run_checked("rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(os.fsdecode(raw.removesuffix(b"\n"))).resolve(strict=True)


def _branch_claims(
    git: Git, rows: list[dict[str, Any]], sessions: list[Session]
) -> dict[str, list[Session]]:
    """A saved branch reservation survives a manual checkout switch or move."""
    common = _common(git)
    identities = {_identity(git.git_dir), _identity(common)}
    registered = {row["path"] for row in rows}
    claims: dict[str, list[Session]] = {}
    for owner in sessions:
        claim = owner.existing_workspace
        if not claim or not claim.branch:
            continue
        matches = (
            owner.git_directory_id in identities
            or owner.directory in registered
            or claim.path in registered
        )
        if not matches:
            # A repository alias can point to a different linked checkout.
            with suppress(ScientistError, OSError):
                matches = _common(Git(resolve_git_dir(owner.directory))) == common
        if matches:
            claims.setdefault(claim.branch, []).append(owner)
    return claims


def _check_branch(
    git: Git, rows: list[dict[str, Any]], sessions: list[Session], item: Session, branch: str | None
) -> None:
    if branch is None:
        return
    if sum(row["branch"] == branch for row in rows) > 1:
        raise CheckoutConflict(f"{branch}: branch has multiple checkouts. Inspect Git worktrees.")
    for owner in _branch_claims(git, rows, sessions).get(branch, []):
        if owner.id != item.id:
            checkout = next((row["path"] for row in rows if row["branch"] == branch), None)
            target = f"{branch} is already checked out at {checkout}" if checkout else branch
            raise CheckoutConflict(f"{target}: claimed by another session ({owner.id})")


def _check_repository_launch(store: SessionStore, item: Session, git: Git, path: Path) -> None:
    # Repository/review mode must not bypass exclusive experiment ownership.
    rows = _inventory(git, path)
    row = next((row for row in rows if row["path"] == str(path)), None)
    if not row or not row["branch"] or row["bare"] or row["locked"]:
        raise SessionConflict("Repository launch requires a verified non-experiment checkout.")
    if row["branch"].startswith("experiments/"):
        raise SessionConflict(
            "The primary checkout is on an experiment branch. Use a non-experiment "
            "repository checkout before launching agents."
        )
    if workspace_warning(store, item, path):
        raise SessionConflict(
            "Repository checkout belongs to another workspace or cannot be verified."
        )
    if item.existing_workspace and Path(item.existing_workspace.path) == path:
        raise SessionConflict("Saved workspace changed branch. Inspect worktrees before launching.")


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
    linked = Git(resolve_git_dir(path), timeout=git.timeout, use_replace_refs=False)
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


def _verified_repo(item: Session) -> ResearchRepository:
    repo = ResearchRepository(item.directory, use_replace_refs=False)
    _verify_directory(item, repo.git_directory_id)
    item.research.resolve(repo)
    return repo


def _create(
    store: SessionStore,
    item: Session,
    git: Git,
    path: Path,
    experiment: str,
    revision: str | None,
    repo: ResearchRepository,
    protected: tuple[Path, ...] = (),
):
    if item.scope == "repository":
        raise SessionConflict(
            "Repository sessions do not claim worktrees in this version. "
            "Use a separate experiment session."
        )
    if not (item.git_directory_id or item.research.experiments or item.research.pinned_excerpts):
        raise SessionConflict(
            "older session has no repository identity or saved evidence; "
            "verify the repository and save a selection or start a new session"
        )
    commit = repo.resolve_revision(experiment, commit=revision)
    branch = None if revision else f"experiments/{experiment}"
    rows = _inventory(git, path.parent)
    if item.existing_workspace or any(r["path"] == str(path) for r in rows):
        current = _inspect_session(store, item, git, path, rows)
        if current["branch"] != branch or current["commit"] != commit:
            raise SessionConflict("session already has a different workspace; use another session")
        if _configured_checkout(Path(current["path"]), protected):
            raise CheckoutConflict("A configured repository uses this checkout.")
        if not item.existing_workspace:
            _bind_managed(store, item, path, current)
        return {**current, "created": False}
    if os.path.lexists(path):
        raise SessionConflict("workspace path already exists; refusing to overwrite it")
    with store.locked():
        _check_branch(git, rows, store.list(strict=True), item, branch)
    for row in rows:
        if path.is_relative_to(row["path"]):
            raise InvalidArgumentError("workspace storage must be outside existing checkouts")
        if branch and row["branch"] == branch:
            return _claim(store, item, git, path.parent, rows, row, commit, protected)
    if _configured_checkout(path, protected):
        raise CheckoutConflict("A configured repository uses this checkout.")
    current = _add_checkout(git, path, branch, commit)
    _bind_managed(store, item, path, current)
    return {**current, "session_id": item.id, "created": True}


def _add_checkout(git: Git, path: Path, branch: str | None, commit: str):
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
    return current


def _bind_managed(store: SessionStore, item: Session, path: Path, current: dict[str, Any]):
    """Persist the verified target before returning a checkout to any caller."""
    with store.locked():
        require_workspace_access(store, item)
        _save_managed_claim(store, item, path, current)


def _save_managed_claim(store: SessionStore, item: Session, path: Path, current: dict[str, Any]):
    """Caller holds the session guard and store lock and has verified ownership."""
    claim = ExistingWorkspace(
        path=str(path),
        branch=current["branch"],
        directory_id=_identity(path),
        storage="session",
        snapshot=current["commit"] if current["detached"] else None,
    )
    if not item.same_workspace_context(store.read(item.id)):
        raise SessionConflict(
            "session changed during checkout; verify and retry workspace creation"
        )
    for owner in _owners(store.list(strict=True), path, path.parent, claim.directory_id):
        if owner.id != item.id:
            raise SessionConflict(f"workspace already reserved by session {owner.id}")
    store.save_claim(item.id, claim)
    item.existing_workspace = claim


def _configured_checkout(path: Path, protected: tuple[Path, ...]) -> bool:
    return any(folder.resolve().is_relative_to(path) for folder in protected)


def _assess(
    git: Git,
    row: dict[str, Any],
    rows: list[dict[str, Any]],
    root: Path,
    bound: set[Path],
    *,
    in_place: bool = False,
    protected: tuple[Path, ...] = (),
) -> dict[str, Any]:
    """Screen for initial reuse. The owning session can keep its own later edits."""
    path = Path(row["path"])
    branch = row["branch"] or ""
    if row["primary"]:
        return {"blocked": "primary checkout"}
    if path.is_relative_to(root) and not _managed(path, root):
        return {"blocked": "invalid managed workspace path"}
    if row["session_id"]:
        return {"blocked": "claimed by another session"}
    if row["locked"] or row["prunable"] or not path.is_dir():
        return {"blocked": "locked, missing or prunable worktree"}
    if not branch.startswith("experiments/") or not ID_PATTERN.fullmatch(branch.split("/", 1)[1]):
        return {"blocked": "not an experiment branch"}
    if path.resolve() != path:
        return {"blocked": "non-canonical checkout path"}
    if _configured_checkout(path, protected):
        return {"blocked": "configured repository uses this checkout"}
    if any(folder.is_relative_to(path) for folder in bound):
        return {"blocked": "saved session uses this checkout as its repository"}
    if root.is_relative_to(path) or any(
        other is not row and Path(other["path"]).is_relative_to(path) for other in rows
    ):
        return {"blocked": "contains workspace storage or another checkout"}
    if sum(other["branch"] == branch for other in rows) != 1:
        return {"blocked": "branch has multiple checkouts"}

    linked = _linked_checkout(git, path, row)
    if _operation_in_progress(linked):
        return {"blocked": "Git operation in progress"}
    if in_place:
        # Stash conflicts can leave unmerged index entries without a MERGE_HEAD.
        # Include the entire index even when the caller is in a subdirectory.
        if linked.run_checked(f"--work-tree={path}", *_CONFIG, "ls-files", "-u", "-z", "--", ":/"):
            return {"blocked": "resolve unmerged Git index entries before adoption"}
        return {"blocked": None}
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
    # Keep metadata in place. Ignored directories
    # are opaque and may contain expensive results, so require manual review.
    counts = {"metadata": 0, "bytecode": 0, "other_untracked": 0, "ignored": 0, "tracked": 0}
    dirty = False
    records = iter(status.split(b"\0"))
    for record in records:
        if not record:
            continue
        code, filename = record[:2], record[3:]
        dirty |= code != b"!!"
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
    return {"blocked": reason, "counts": counts, "dirty": dirty}


def _operation_in_progress(linked: Git) -> bool:
    markers = (
        "index.lock",
        "HEAD.lock",
        "MERGE_HEAD",
        "REVERT_HEAD",
        "CHERRY_PICK_HEAD",
        "BISECT_START",
        "rebase-apply",
        "rebase-merge",
        "sequencer",
    )
    return any(os.path.lexists(linked.git_dir / marker) for marker in markers)


def _list(git: Git, root: Path, store: SessionStore, audit: bool, protected: tuple[Path, ...] = ()):
    rows = _inventory(git, root)
    sessions = store.list(strict=True)
    has_claims = any(s.existing_workspace for s in sessions)
    bound = {Path(s.directory) for s in sessions}
    claims = _branch_claims(git, rows, sessions) if audit else {}
    activity = None
    for row in rows:
        path = Path(row["path"])
        identity = None
        if has_claims:
            with suppress(OSError):  # Missing checkouts can still be reserved by path.
                identity = _identity(path)
        owners = list(_owners(sessions, path, root, identity))
        reason = None
        if len(owners) > 1:
            raise SessionConflict(f"conflicting workspace claims at {path}")
        if owners:
            row["session_id"] = owners[0].id
        if owners and (claim := owners[0].existing_workspace):
            row["storage"] = claim.storage
            if claim.path != str(path) or claim.directory_id != identity:
                reason = "claimed worktree moved or changed directory"
            elif (
                claim.branch != row["branch"]
                or row["locked"]
                or (claim.snapshot and claim.snapshot != row["commit"])
            ):
                reason = "claimed worktree changed branch or was locked"
        if audit:
            try:
                if not reason and claims.get(row["branch"]) and not owners:
                    reason = "branch reserved by another session"
                row["reuse"] = (
                    {"blocked": reason}
                    if reason
                    else _assess(git, row, rows, root, bound, protected=protected)
                )
                if not row["reuse"]["blocked"]:
                    if activity is None:
                        activity = local_activity()
                    if activity.status(path) == "in_use":
                        row["reuse"]["blocked"] = "local process using checkout"
            except (ScientistError, OSError) as exc:
                row["reuse"] = {"blocked": str(exc)}
    return rows


def _identity(path: Path) -> tuple[int, int]:
    info = path.stat()
    return info.st_dev, info.st_ino


def _inspect_session(
    store: SessionStore, item: Session, git: Git, path: Path, rows: list[dict[str, Any]]
):
    claim = item.existing_workspace
    if claim is None:
        current = _inspect(git, path, rows)
        with store.locked():
            _check_branch(git, rows, store.list(strict=True), item, current["branch"])
        return {**current, "session_id": item.id}
    source = Path(claim.path)
    if claim.storage == "session" and not _managed(source, path.parent):
        raise SessionConflict("managed workspace path changed")
    if source != path and any(r["path"] == str(path) for r in rows):
        raise SessionConflict("session has both a managed workspace and an existing claim")
    if any(r["path"] == str(source) and r["prunable"] for r in rows):
        raise SessionConflict("workspace is missing or invalid; inspect Git worktrees")
    if not source.is_absolute() or source.resolve() != source or not source.is_dir():
        raise SessionConflict("claimed worktree is missing or moved; inspect Git worktrees")
    if _identity(source) != claim.directory_id:
        raise SessionConflict("claimed worktree directory changed")
    with store.locked():
        owners = [
            s.id for s in _owners(store.list(strict=True), source, path.parent, claim.directory_id)
        ]
        if owners != [item.id]:
            raise SessionConflict("missing or conflicting workspace claims")
    current = _inspect(git, source, rows)
    if current["branch"] != claim.branch or current["locked"]:
        raise SessionConflict("claimed worktree changed branch or was locked")
    if claim.snapshot and claim.snapshot != current["commit"]:
        raise SessionConflict("detached snapshot changed commit; inspect Git worktrees")
    with store.locked():
        _check_branch(git, rows, store.list(strict=True), item, current["branch"])
    return {**current, "session_id": item.id, "storage": claim.storage}


def _claim(
    store: SessionStore,
    item: Session,
    git: Git,
    root: Path,
    rows: list[dict[str, Any]],
    row: dict[str, Any],
    commit: str,
    protected: tuple[Path, ...] = (),
):
    """Reserve a pre-existing checkout without changing the working tree or Git locks."""
    source = Path(row["path"])
    error = f"{row['branch']} is already checked out at {source}"
    with store.locked():
        sessions = store.list(strict=True)
        bound = {Path(s.directory) for s in sessions}
        if source.is_dir():
            identity = _identity(source)
            for owner in _owners(sessions, source, root, identity):
                raise CheckoutConflict(f"{error}: claimed by another session ({owner.id})")
    check = _assess(git, row, rows, root, bound, protected=protected)
    if check["blocked"]:
        raise CheckoutConflict(
            f"{error}: {check['blocked']}. Do not substitute a detached revision."
        )
    if local_activity().status(source) == "in_use":
        raise CheckoutConflict(f"{error}: a local process is using this checkout")
    claim = ExistingWorkspace(
        path=str(source),
        branch=row["branch"],
        directory_id=_identity(source),
        storage="session" if _managed(source, root) else "existing",
    )
    # A simple dirty flag cannot distinguish harmless metadata from local work.
    # Repeat the full screen against a fresh registration, including ignored files.
    fresh = _inventory(git, root)
    candidate = next((r for r in fresh if r["path"] == str(source)), None)
    if not candidate or candidate["branch"] != claim.branch or candidate["commit"] != commit:
        raise SessionConflict("branch tip changed while claiming worktree; retry")
    check = _assess(git, candidate, fresh, root, bound, protected=protected)
    if check["blocked"]:
        raise SessionConflict(f"{error}: {check['blocked']}")
    if candidate not in _inventory(git, root):
        raise SessionConflict("worktree changed during final status check; retry")
    # The common Git lock serializes checkouts. Publish the claim under the session
    # lock too, so renames, research updates and competing claims cannot be lost.
    with store.locked():
        if store.read(item.id) != item:
            raise SessionConflict("session changed; retry workspace creation")
        require_workspace_access(store, item)
        sessions = store.list(strict=True)
        _check_branch(git, fresh, sessions, item, claim.branch)
        if local_activity().status(source) == "in_use":
            raise CheckoutConflict(f"{error}: a local process is using this checkout")
        for owner in _owners(sessions, source, root, claim.directory_id):
            raise CheckoutConflict(f"{error}: claimed by another session ({owner.id})")
        for other in sessions:
            if Path(other.directory).is_relative_to(source):
                raise SessionConflict(f"{error}: saved session uses this checkout")
        if _identity(source) != claim.directory_id or source.resolve() != source:
            raise SessionConflict("worktree directory changed while claiming worktree; retry")
        store.save_claim(item.id, claim)
        item.existing_workspace = claim
    return {
        **candidate,
        "dirty": check["dirty"],
        "session_id": item.id,
        "storage": claim.storage,
        "created": False,
    }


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


def _storage(store: SessionStore) -> Path:
    if any(k in _SAFE_ENV or k in os.environ for k in _REDIRECT):
        raise InvalidArgumentError(
            "unset Git repository and index overrides before workspace commands"
        )
    root = store.root.parent.resolve() / "workspaces"
    if root.is_symlink():
        raise InvalidArgumentError("workspace storage cannot be a symlink")
    return root


@contextmanager
def _repository_guard(git: Git):
    """Serialize checkout creation, reuse and removal across linked worktrees."""
    fd = os.open(_common(git), os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@contextmanager
def _checkout_guard(store: SessionStore, item: Session, git: Git):
    with _repository_guard(git), store.workspace_guard(item.id):
        with store.locked():
            current = store.read(item.id)
            require_workspace_access(store, current)
            if current != item:
                raise SessionConflict("session changed; retry workspace creation")
        yield


@contextmanager
def launch_workspace(
    store: SessionStore, item: Session, config: Path | None, mode: str, experiment: str | None
):
    """Yield under both the store lock and session guard for the agent lock handoff."""
    if item.scope == "repository":
        if mode == "experiment" or experiment is not None:
            raise SessionConflict(
                "Repository sessions launch from the repository without claiming an experiment."
            )
        mode = "repository" if mode == "auto" else mode
    if mode in ("repository", "review"):
        if item.alias is not None:
            verify_alias(item.alias, item.directory, config)
        repo = _verified_repo(item)
        git = Git(resolve_git_dir(repo.path), use_replace_refs=False)
        with _repository_guard(git), store.locked(), store.workspace_guard(item.id):
            _check_repository_launch(store, item, git, repo.path.resolve())
            yield None
        return
    from .cli import _configured_paths

    protected = tuple(_configured_paths(config).values())
    root = _storage(store)
    path = root / item.id
    git = _session_repo(item, config)
    with _checkout_guard(store, item, git):
        current = _prepare_launch(store, item, git, path, mode, experiment, protected)
        with store.locked():
            if current is None:
                _check_repository_launch(store, item, git, Path(item.directory))
            else:
                target = Path(current["path"])
                if _configured_checkout(target, protected):
                    raise CheckoutConflict("A configured repository uses this checkout.")
                if local_activity().status(target) == "in_use":
                    raise CheckoutConflict("A local process is using this checkout.")
            yield current


def _matches_legacy_target(item: Session, current: dict[str, Any]) -> bool:
    """Without a saved claim, only a single selection can identify the checkout."""
    selected = item.research.experiments
    return (
        len(selected) == 1
        and current["commit"] == selected[0].commit
        and (current["detached"] or current["branch"] == f"experiments/{selected[0].id}")
    )


def _prepare_launch(
    store: SessionStore,
    item: Session,
    git: Git,
    path: Path,
    mode: str,
    experiment: str | None,
    protected: tuple[Path, ...] = (),
) -> dict[str, Any] | None:
    root = path.parent
    repo = _verified_repo(item)
    rows = _inventory(git, root)
    if (
        item.existing_workspace
        or os.path.lexists(path)
        or any(r["path"] == str(path) for r in rows)
    ):
        current = _inspect_session(store, item, git, path, rows)
        if experiment and current["branch"] != f"experiments/{experiment}":
            raise SessionConflict("session already has a different workspace; use another session")
    elif mode == "experiment":
        if not experiment or not ID_PATTERN.fullmatch(experiment):
            raise InvalidArgumentError("choose a valid experiment ID")
        current = _create(store, item, git, path, experiment, None, repo, protected)
    elif len(item.research.experiments) == 1:
        selected = item.research.experiments[0]
        tip = repo.resolve_revision(selected.id)
        historical = selected.commit != tip
        current = _create(
            store,
            item,
            git,
            path,
            selected.id,
            selected.commit if historical else None,
            repo,
            protected,
        )
    else:
        return None

    if _configured_checkout(Path(current["path"]), protected):
        raise CheckoutConflict("A configured repository uses this checkout.")
    branch = current["branch"]
    if current["locked"] or current["initializing"]:
        raise SessionConflict("workspace is locked or incomplete; inspect Git worktrees")
    if branch is not None:
        with store.locked():
            _check_branch(git, _inventory(git, root), store.list(strict=True), item, branch)
        if not branch.startswith("experiments/") or not ID_PATTERN.fullmatch(
            branch.split("/", 1)[1]
        ):
            raise SessionConflict("workspace is no longer on an experiment branch")
        if repo.resolve_revision(branch.split("/", 1)[1]) != current["commit"]:
            raise SessionConflict("workspace tip changed; retry launch")
    elif not current["detached"]:
        raise SessionConflict("cannot verify workspace branch")
    if not item.existing_workspace:
        # A pre-Phase 2 checkout or interrupted claim has no trustworthy target.
        # Never adopt whatever branch or detached HEAD happens to be there.
        if not experiment and not _matches_legacy_target(item, current):
            raise SessionConflict(
                "workspace target is unverified; inspect it and confirm with "
                "workspace create --experiment ID [--revision FULL_SHA]"
            )
        _bind_managed(store, item, path, current)
    return current


def workspace_command(args: argparse.Namespace) -> Any:
    from .cli import _target

    store = SessionStore()
    try:
        root = _storage(store)
        if args.action == "cleanup":
            from .cli import _configured_paths
            from .workspace_cleanup import cleanup_command

            # Resolve aliases and protect configured roots from the same snapshot,
            # even when cleanup targets the current directory or an explicit path.
            paths = _configured_paths(args.repos)
            directory, _ = _target(args, paths=paths)
            return cleanup_command(args, store, directory, tuple(paths.values()))
        if args.action == "branches":
            from .branch_workspaces import branch_workspaces
            from .cli import _configured_paths

            paths = _configured_paths(args.repos)
            directory, _ = _target(args, paths=paths)
            return branch_workspaces(
                store, ResearchRepository(directory, use_replace_refs=False), tuple(paths.values())
            )
        if args.action == "list":
            directory, _ = _target(args)
            git = Git(resolve_git_dir(directory), use_replace_refs=False)
            from .cli import _configured_paths

            protected = tuple(_configured_paths(args.repos).values()) if args.audit else ()
            return _list(git, root, store, args.audit, protected)
        if args.repo is not None:
            raise InvalidArgumentError("a session already identifies its repository")
        key = session_id(args)
        if key is None:
            raise InvalidArgumentError("specify --session or set SCIENTIST_SESSION")
        item = store.read(key)
        git = _session_repo(item, args.repos)
        path = root / key
        if args.action == "inspect":
            if item.scope == "repository":
                _verified_repo(item)
                return {"session_id": item.id, "scope": item.scope, "workspaces": []}
            info = git.git_dir.stat()
            _verify_directory(item, (info.st_dev, info.st_ino))
            return _inspect_session(store, item, git, path, _inventory(git, root))
        from .cli import _configured_paths

        protected = tuple(_configured_paths(args.repos).values())
        with _checkout_guard(store, item, git):
            return _create(
                store,
                item,
                git,
                path,
                args.experiment,
                args.revision,
                _verified_repo(item),
                protected,
            )
    except OSError as exc:
        raise InvalidArgumentError(f"cannot access workspace: {exc}") from exc
