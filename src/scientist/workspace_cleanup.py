"""Explicit, repository-scoped removal of verified Scientist worktrees only."""

from __future__ import annotations

import hashlib
import os
import subprocess
from contextlib import nullcontext, suppress
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .errors import InvalidArgumentError, ScientistError
from .git import Git, resolve_git_dir
from .repository import ResearchRepository
from .session_cli import session_id
from .session_owner import SessionConflict, require_detached
from .session_store import ExistingWorkspace, Session, SessionStore
from .workspaces import (
    _CONFIG,
    _identity,
    _inventory,
    _linked_checkout,
    _managed,
    _operation_in_progress,
    _owners,
    _repository_guard,
    _storage,
)

_ERRORS = (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired, ScientistError)
Plan = dict[str, Any]


class Assignment(BaseModel):
    """Keep only the last assignment, never the closed session's research or agent data."""

    model_config = ConfigDict(extra="forbid", strict=True)
    session: str = Field(pattern="^[0-9a-f]{32}$")
    repository: tuple[int, int]
    claim: ExistingWorkspace

    @classmethod
    def from_session(cls, item: Session) -> Assignment | None:
        claim = item.existing_workspace
        if not item.git_directory_id or not claim or claim.storage != "session":
            return None
        return cls(session=item.id, repository=item.git_directory_id, claim=claim)


def _records(store: SessionStore) -> Path:
    folder = store.root.parent.resolve() / "closed-workspaces"
    if folder.is_symlink():
        raise SessionConflict("Cannot verify closed workspace storage.")
    return folder


def remember_assignment(store: SessionStore, item: Session) -> None:
    # A later session can inherit a folder with a different ID. Replace the
    # previous assignment by folder, but require the latest session ID to remove it.
    record = Assignment.from_session(item)
    if record:
        path = Path(record.claim.path)
        if _managed(path, store.root.parent.resolve() / "workspaces"):
            folder = _records(store)
            folder.mkdir(mode=0o700, exist_ok=True)
            store._write(folder / (path.name + ".json"), record)


def _read(path: Path) -> Assignment | None:
    if not path.is_symlink() and path.is_file():
        with suppress(OSError, ValueError):
            return Assignment.model_validate_json(path.read_bytes())
    return None


def _strict(git: Git, *args: str, data: bytes | None = None) -> bytes:
    result = git.run(*_CONFIG, *args, input_bytes=data)
    if result.returncode or result.stderr.strip():
        raise SessionConflict("Git could not verify this checkout. Check permissions and refresh.")
    return result.stdout


def _check_private_state(linked: Git) -> None:
    if _operation_in_progress(linked):
        raise SessionConflict("Git operation in progress.")
    # These refs disappear with the linked Git directory. They can point to
    # objects that have never appeared in HEAD or its reflog.
    if _strict(
        linked,
        "for-each-ref",
        "--count=1",
        "--format=%(refname)",
        "refs/worktree/",
        "refs/bisect/",
        "refs/rewritten/",
    ):
        raise SessionConflict("Preserve and clear worktree-specific Git refs before removal.")


def _check_files(linked: Git, path: Path) -> None:
    _check_private_state(linked)
    # git worktree remove can discard ignored files. Do not use the ordinary
    # dashboard dirty flag, or the more permissive metadata rules for reuse.
    tree = f"--work-tree={path}"
    index = _strict(linked, tree, "ls-files", "--stage", "-v", "-z")
    if any(
        entry and not entry.startswith((b"H 100", b"H 120000 ")) for entry in index.split(b"\0")
    ):
        raise SessionConflict("Check submodules, sparse, unmerged or assume-unchanged files.")
    reflog = _strict(linked, "reflog", "show", "--format=%H", "HEAD")
    if _strict(
        linked,
        "rev-list",
        "--max-count=1",
        "HEAD",
        "--not",
        "--branches",
        "--tags",
        "--stdin",
        data=reflog,
    ):
        raise SessionConflict("Preserve detached or reflog-only commits on a local branch first.")
    status = _strict(
        linked,
        tree,
        "status",
        "--porcelain=v1",
        "-z",
        "--ignored=matching",
        "--untracked-files=normal",
        "--ignore-submodules=none",
    )
    if status:
        raise SessionConflict("Review staged, modified, untracked or ignored files before removal.")


class Cleanup:
    def __init__(self, store: SessionStore, repo: ResearchRepository, protected: tuple[Path, ...]):
        self.store = store
        self.repo = repo
        self.protected = protected
        self.root = _storage(store)
        self.records = _records(store)
        self.git = Git(resolve_git_dir(repo.path), timeout=10, use_replace_refs=False)
        self._check_repo()

    def _check_repo(self):
        if _identity(self.git.git_dir) != self.repo.git_directory_id:
            raise SessionConflict("Repository identity changed. Refresh Explorer.")

    def _check_owners(self, record: Assignment, sessions: list[Session], closing: Session | None):
        path = Path(record.claim.path)
        allowed = closing.id if closing else None
        owners = _owners(sessions, path, self.root, record.claim.directory_id)
        if any(owner.id != allowed for owner in owners):
            raise SessionConflict("Another session owns this workspace.")
        for other in sessions:
            if other.id == record.session and other != closing:
                raise SessionConflict("Session is open or changed. Refresh Sessions.")
            if Path(other.directory).is_relative_to(path):
                raise SessionConflict("A saved session uses this checkout as its repository.")
            claim = other.existing_workspace
            if other.id != allowed and claim and Path(claim.path).is_relative_to(path):
                raise SessionConflict("Another workspace is inside this checkout.")

    def _verify_checkout(self, record: Assignment, row: Plan, rows: list[Plan]) -> Git:
        path = Path(row["path"])
        claim = record.claim
        if (
            record.repository != self.repo.git_directory_id
            or claim.storage != "session"
            or claim.path != str(path)
            or not _managed(path, self.root)
            or row["primary"]
            or row["bare"]
            or path == self.repo.path.resolve()
        ):
            raise SessionConflict("Not a verified Scientist-managed linked checkout.")
        if row["prunable"] or row["locked"] or row["initializing"] or not path.is_dir():
            raise SessionConflict(
                "Worktree is locked, incomplete or missing. Inspect Git worktrees."
            )
        if path.resolve() != path or _identity(path) != claim.directory_id:
            raise SessionConflict("Workspace moved or was replaced.")
        if Path.cwd().is_relative_to(path):
            raise SessionConflict("Leave the workspace before removing it.")
        if any(folder.resolve().is_relative_to(path) for folder in self.protected):
            raise SessionConflict("A configured repository uses this workspace.")
        if any(other != row and Path(other["path"]).is_relative_to(path) for other in rows):
            raise SessionConflict("Another registered checkout is inside the workspace.")
        if (
            not row["commit"]
            or row["branch"] != claim.branch
            or (claim.snapshot and (not row["detached"] or claim.snapshot != row["commit"]))
        ):
            raise SessionConflict("Branch or detached commit changed. Preserve any new work.")
        return _linked_checkout(self.git, path, row)

    @staticmethod
    def _token(record: Assignment, row: Plan, linked: Git, closing: Session | None) -> str:
        # Bind the preview to the current checkout, including Git's registration.
        identity = (
            record.model_dump_json(),
            row["commit"],
            _identity(linked.git_dir),
            closing.updated if closing else "closed",
        )
        return hashlib.sha256(repr(identity).encode()).hexdigest()

    def preview(self, closing: Session | None = None, key: str | None = None) -> list[Plan]:
        with self.store.locked():
            sessions = self.store.list(strict=True)
            if closing:
                if self.store.read(closing.id) != closing:
                    raise SessionConflict("Session changed. Refresh Sessions.")
                require_detached(self.store, closing)
            elif key and any(s.id == key for s in sessions):
                raise SessionConflict("Session is still open. Close it before cleanup.")
        rows = _inventory(self.git, self.root)
        managed = {Path(row["path"]): row for row in rows if _managed(Path(row["path"]), self.root)}
        if closing:
            assignment = Assignment.from_session(closing)
            if not assignment or not _managed(Path(assignment.claim.path), self.root):
                raise SessionConflict("Only a saved managed worktree can be removed.")
            records = {Path(assignment.claim.path): assignment}
        else:
            records = {}
            for file in self.records.glob("*.json"):
                path = self.root / file.stem
                if not _managed(path, self.root):
                    continue
                record = _read(file)
                if (
                    record
                    and record.repository == self.repo.git_directory_id
                    and record.claim.path == str(path)
                ):
                    records[path] = record
            for path in managed:
                records.setdefault(path, None)
        plans = []
        for path, record in records.items():
            if key and (not record or record.session != key):
                continue
            if not closing and any(
                _owners(sessions, path, self.root, record.claim.directory_id if record else None)
            ):
                continue
            row = managed.get(path)
            plan = {
                "session": record.session if record else path.name,
                "path": str(path),
                "branch": row["branch"] if row else None,
                "commit": row["commit"] if row else None,
            }
            try:
                if not record:
                    raise SessionConflict("No verified assignment. Inspect this worktree manually.")
                if not row:
                    raise SessionConflict(
                        "Git registration missing or moved. Inspect Git worktrees."
                    )
                self._check_owners(record, sessions, closing)
                linked = self._verify_checkout(record, row, rows)
                _check_files(linked, path)
                plan["token"] = self._token(record, row, linked, closing)
            except SessionConflict as exc:
                plan["blocked"] = str(exc)
            except _ERRORS:
                plan["blocked"] = "Cannot verify the checkout. Inspect Git worktrees."
            plans.append(plan)
        return sorted(plans, key=lambda plan: plan["session"])

    def one(self, key: str, closing: Session | None = None) -> Plan:
        plans = self.preview(closing, key)
        if len(plans) != 1:
            raise SessionConflict("No unique unused workspace for this session in the repository.")
        return plans[0]

    def remove(self, key: str, token: str, closing: Session | None = None) -> Plan:
        # Serialize with creation/reuse and reject an attach, changed assignment,
        # or edited tree between the user preview and this fresh verification.
        guard = self.store.workspace_guard(key) if closing else nullcontext()
        with _repository_guard(self.git), guard:
            plan = self.one(key, closing)
            if not token or plan.get("token") != token:
                raise SessionConflict(
                    plan.get("blocked") or "Workspace changed. Refresh before removing."
                )
            path = Path(plan["path"])
            file = self.records / (path.name + ".json")
            record = Assignment.from_session(closing) if closing else _read(file)
            if not record or record.session != key or record.claim.path != str(path):
                raise SessionConflict("Assignment changed. Refresh before removing.")
            # Independent Git processes do not participate in Scientist's locks.
            # Re-read the registration after the potentially long history scan.
            rows = _inventory(self.git, self.root)
            row = next((r for r in rows if r["path"] == str(path)), None)
            if not row:
                raise SessionConflict("Workspace registration changed. Refresh before removing.")
            linked = self._verify_checkout(record, row, rows)
            if self._token(record, row, linked, closing) != token:
                raise SessionConflict("Workspace changed. Refresh before removing.")
            # Keep the history scan outside the lock. Recheck private state and
            # ignored output after waiting for other session operations.
            with self.store.locked():
                if closing:
                    if self.store.read(key) != closing:
                        raise SessionConflict("Session changed. Refresh Sessions.")
                    require_detached(self.store, closing)
                elif _read(file) != record:
                    raise SessionConflict("Assignment changed. Refresh before removing.")
                self._check_owners(record, self.store.list(strict=True), closing)
                self._check_repo()
                if path.resolve() != path or _identity(path) != record.claim.directory_id:
                    raise SessionConflict("Workspace directory changed. Refresh before removing.")
                _check_private_state(linked)
                # Git checks tracked changes itself but can discard ignored files.
                if _strict(
                    linked,
                    f"--work-tree={path}",
                    "-c",
                    "core.untrackedCache=false",
                    "ls-files",
                    "--others",
                    "--directory",
                    "--no-empty-directory",
                    "-z",
                ):
                    raise SessionConflict("Workspace changed. Inspect local files and refresh.")
                result = self.git.run(*_CONFIG, "worktree", "remove", "--", str(path))
                if result.returncode or os.path.lexists(path):
                    raise SessionConflict(
                        "Git could not remove this workspace. Inspect Git worktrees."
                    )
                if closing:
                    self.store.remove_guarded(key)
                with suppress(FileNotFoundError):
                    file.unlink()
                return {"removed": True, "session": key, "closed": closing is not None}


def cleanup_command(args, store: SessionStore, directory: str | Path, protected: tuple[Path, ...]):
    if not args.dry_run and not args.session:
        raise InvalidArgumentError("cleanup requires --dry-run or an explicit --session ID")
    service = Cleanup(store, ResearchRepository(directory, use_replace_refs=False), protected)
    if not args.session:
        return service.preview()
    key = session_id(args)
    plan = service.one(key)
    if args.dry_run:
        return plan
    if "blocked" in plan:
        raise SessionConflict(plan["blocked"])
    return service.remove(key, plan["token"])
