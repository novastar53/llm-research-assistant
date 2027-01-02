"""Explicit, repository-scoped removal of verified linked worktrees."""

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
from .workspace_activity import Activity, local_activity
from .workspaces import (
    _CONFIG,
    _branch_claims,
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


class UnclaimedCheckout(BaseModel):
    """An ephemeral identity, never a saved session assignment."""

    model_config = ConfigDict(extra="forbid", strict=True)
    path: str
    branch: str | None
    snapshot: str | None
    directory_id: tuple[int, int]
    storage: str = "existing"


class UnclaimedAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session: None = None
    repository: tuple[int, int]
    claim: UnclaimedCheckout


CleanupAssignment = Assignment | UnclaimedAssignment

UNCLAIMED_WARNING = (
    "Local activity checks cannot identify every idle or unregistered Codex/Claude "
    "conversation. Confirm that no agent, editor or job still needs this checkout."
)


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

    def _check_owners(
        self,
        record: CleanupAssignment,
        sessions: list[Session],
        closing: Session | None,
        rows: list[Plan],
    ):
        path = Path(record.claim.path)
        allowed = closing.id if closing else None
        owners = _owners(sessions, path, self.root, record.claim.directory_id)
        if any(owner.id != allowed for owner in owners):
            raise SessionConflict("Another session owns this workspace.")
        if record.claim.branch and any(
            owner.id != allowed
            for owner in _branch_claims(self.git, rows, sessions).get(record.claim.branch, [])
        ):
            raise SessionConflict("Experiment branch is reserved by another session.")
        for other in sessions:
            if other.id == record.session and other != closing:
                raise SessionConflict("Session is open or changed. Refresh Sessions.")
            if Path(other.directory).is_relative_to(path):
                raise SessionConflict("A saved session uses this checkout as its repository.")
            claim = other.existing_workspace
            if other.id != allowed and claim and Path(claim.path).is_relative_to(path):
                raise SessionConflict("Another workspace is inside this checkout.")

    def _verify_checkout(self, record: CleanupAssignment, row: Plan, rows: list[Plan]) -> Git:
        path = Path(row["path"])
        claim = record.claim
        if (
            record.repository != self.repo.git_directory_id
            or claim.path != str(path)
            or (
                isinstance(record, Assignment)
                and (claim.storage != "session" or not _managed(path, self.root))
            )
            or (
                isinstance(record, UnclaimedAssignment)
                and (path.is_relative_to(self.root) or self.root.is_relative_to(path))
            )
            or row["primary"]
            or row["bare"]
            or path == self.repo.path.resolve()
        ):
            raise SessionConflict("Not a verified removable linked checkout.")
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
            or (row["detached"] != (claim.branch is None))
            or (claim.snapshot and (not row["detached"] or claim.snapshot != row["commit"]))
        ):
            raise SessionConflict("Branch or detached commit changed. Preserve any new work.")
        return _linked_checkout(self.git, path, row)

    @staticmethod
    def _token(record: CleanupAssignment, row: Plan, linked: Git, closing: Session | None) -> str:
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
        activity = None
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
                self._check_owners(record, sessions, closing, rows)
                linked = self._verify_checkout(record, row, rows)
                if activity is None:
                    activity = local_activity()
                if activity.status(path) == "in_use":
                    raise SessionConflict("A local process is using this checkout.")
                _check_files(linked, path)
                plan["token"] = self._token(record, row, linked, closing)
            except SessionConflict as exc:
                plan["blocked"] = str(exc)
            except _ERRORS:
                plan["blocked"] = "Cannot verify the checkout. Inspect Git worktrees."
            plans.append(plan)
        return sorted(plans, key=lambda plan: plan["session"])

    def _unclaimed_record(self, row: Plan) -> UnclaimedAssignment:
        path = Path(row["path"])
        return UnclaimedAssignment(
            repository=self.repo.git_directory_id,
            claim=UnclaimedCheckout(
                path=str(path),
                branch=row["branch"],
                snapshot=row["commit"] if row["detached"] else None,
                directory_id=_identity(path),
            ),
        )

    def _unclaimed_plan(
        self, row: Plan, rows: list[Plan], sessions: list[Session], activity: Activity
    ) -> Plan:
        path = Path(row["path"])
        plan = {
            "session": None,
            "kind": "unclaimed",
            "path": str(path),
            "branch": row["branch"],
            "commit": row["commit"],
            "activity": activity.status(path),
            "warning": UNCLAIMED_WARNING,
        }
        try:
            if row["locked"] or row["prunable"] or row["initializing"] or not path.is_dir():
                raise SessionConflict(
                    "Worktree is locked, incomplete or missing. Inspect Git worktrees."
                )
            record = self._unclaimed_record(row)
            self._check_owners(record, sessions, None, rows)
            linked = self._verify_checkout(record, row, rows)
            if plan["activity"] == "in_use":
                raise SessionConflict("A local process is using this checkout.")
            _check_files(linked, path)
            plan["token"] = self._token(record, row, linked, None)
        except SessionConflict as exc:
            plan["blocked"] = str(exc)
        except _ERRORS:
            plan["blocked"] = "Cannot verify the checkout. Inspect Git worktrees."
        return plan

    def preview_unclaimed(self) -> list[Plan]:
        with self.store.locked():
            sessions = self.store.list(strict=True)
        rows = _inventory(self.git, self.root)
        candidates = [
            row
            for row in rows
            if not row["primary"]
            and not row["bare"]
            and not Path(row["path"]).is_relative_to(self.root)
            and not self.root.is_relative_to(Path(row["path"]))
            and not any(_owners(sessions, Path(row["path"]), self.root, None))
        ]
        if not candidates:
            return []
        activity = local_activity()
        return sorted(
            (self._unclaimed_plan(row, rows, sessions, activity) for row in candidates),
            key=lambda plan: plan["path"],
        )

    def remove_unclaimed(self, path: str, token: str, confirm_unused: bool) -> Plan:
        if not confirm_unused:
            raise InvalidArgumentError("Confirm that no agent, editor or job needs this checkout.")
        with _repository_guard(self.git):
            rows = _inventory(self.git, self.root)
            row = next((r for r in rows if r["path"] == path), None)
            if not row:
                raise SessionConflict("No exact worktree registration. Refresh before removing.")
            with self.store.locked():
                sessions = self.store.list(strict=True)
            plan = self._unclaimed_plan(row, rows, sessions, local_activity())
            if not token or plan.get("token") != token:
                raise SessionConflict(
                    plan.get("blocked") or "Workspace changed. Refresh before removing."
                )
            record = self._unclaimed_record(row)
            # Recheck after the history scan and immediately before invoking Git.
            rows = _inventory(self.git, self.root)
            current = next((r for r in rows if r["path"] == path), None)
            if not current:
                raise SessionConflict("Workspace registration changed. Refresh before removing.")
            linked = self._verify_checkout(record, current, rows)
            if self._token(record, current, linked, None) != token:
                raise SessionConflict("Workspace changed. Refresh before removing.")
            with self.store.locked():
                self._check_repo()
                if local_activity().status(Path(path)) == "in_use":
                    raise SessionConflict("A local process is using this checkout.")
                rows = _inventory(self.git, self.root)
                current = next((r for r in rows if r["path"] == path), None)
                if not current:
                    raise SessionConflict(
                        "Workspace registration changed. Refresh before removing."
                    )
                self._check_owners(record, self.store.list(strict=True), None, rows)
                linked = self._verify_checkout(record, current, rows)
                if self._token(record, current, linked, None) != token:
                    raise SessionConflict("Workspace changed. Refresh before removing.")
                _check_files(linked, Path(path))
                self._check_extra_files(linked, Path(path))
                result = self.git.run(*_CONFIG, "worktree", "remove", "--", path)
                if result.returncode or os.path.lexists(path):
                    raise SessionConflict(
                        "Git could not remove this workspace. Inspect Git worktrees."
                    )
                return {"removed": True, "session": None, "path": path, "closed": False}

    @staticmethod
    def _check_extra_files(linked: Git, path: Path) -> None:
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
                rows = _inventory(self.git, self.root)
                row = next((r for r in rows if r["path"] == str(path)), None)
                if not row:
                    raise SessionConflict(
                        "Workspace registration changed. Refresh before removing."
                    )
                self._check_owners(record, self.store.list(strict=True), closing, rows)
                linked = self._verify_checkout(record, row, rows)
                if self._token(record, row, linked, closing) != token:
                    raise SessionConflict("Workspace changed. Refresh before removing.")
                if local_activity().status(path) == "in_use":
                    raise SessionConflict("A local process is using this checkout.")
                self._check_repo()
                if path.resolve() != path or _identity(path) != record.claim.directory_id:
                    raise SessionConflict("Workspace directory changed. Refresh before removing.")
                _check_private_state(linked)
                self._check_extra_files(linked, path)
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
    if args.path is not None:
        if (
            args.session
            or args.dry_run
            or args.include_unclaimed
            or not args.token
            or not args.confirm_unused
        ):
            raise InvalidArgumentError(
                "Use --path PATH --token TOKEN --confirm-unused after reviewing "
                "--dry-run --include-unclaimed."
            )
        service = Cleanup(store, ResearchRepository(directory, use_replace_refs=False), protected)
        return service.remove_unclaimed(args.path, args.token, args.confirm_unused)
    if (
        args.token
        or args.confirm_unused
        or (args.include_unclaimed and (not args.dry_run or args.session))
    ):
        raise InvalidArgumentError(
            "Use --dry-run --include-unclaimed to preview unclaimed worktrees."
        )
    if not args.dry_run and not args.session:
        raise InvalidArgumentError("cleanup requires --dry-run or an explicit --session ID")
    service = Cleanup(store, ResearchRepository(directory, use_replace_refs=False), protected)
    if not args.session:
        return service.preview() + (service.preview_unclaimed() if args.include_unclaimed else [])
    key = session_id(args)
    plan = service.one(key)
    if args.dry_run:
        return plan
    if "blocked" in plan:
        raise SessionConflict(plan["blocked"])
    return service.remove(key, plan["token"])
