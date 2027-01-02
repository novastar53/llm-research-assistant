"""Private, local research coordinates. Evidence contents always come from Git."""

from __future__ import annotations

import fcntl
import os
import re
import tempfile
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .errors import InvalidArgumentError
from .evidence import Selection
from .models import HEX_PATTERN, ID_PATTERN
from .repository import ResearchRepository
from .session_files import read_record, session_root

MAX_SESSIONS = 64
ExperimentId = Annotated[str, Field(pattern=ID_PATTERN.pattern)]
SessionName = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f\x7f]+$")]


class Research(Selection):
    focus: ExperimentId | None = None

    def validate_targets(self) -> None:
        super().validate_targets()
        if self.focus is not None and not any(item.id == self.focus for item in self.experiments):
            raise InvalidArgumentError("focus must be in the selection")


class ExistingWorkspace(BaseModel):
    """Bind an existing checkout or remember a launched managed worktree."""

    model_config = ConfigDict(extra="forbid", strict=True)
    path: str
    branch: str | None
    directory_id: tuple[int, int]
    storage: Literal["existing", "session"] = "existing"
    snapshot: str | None = None

    @model_validator(mode="after")
    def check_target(self):
        if self.branch is None:
            if self.storage != "session" or not HEX_PATTERN.fullmatch(self.snapshot or ""):
                raise ValueError("a detached workspace requires a saved commit")
        elif (
            self.snapshot is not None
            or not self.branch.startswith("experiments/")
            or not ID_PATTERN.fullmatch(self.branch.split("/", 1)[1])
        ):
            raise ValueError("invalid workspace branch")
        return self

    def matches(self, path: Path, identity: tuple[int, int] | None) -> bool:
        return self.path == str(path) or self.directory_id == identity


class Session(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1, 2]
    scope: Literal["experiment", "repository"] = "experiment"
    id: str = Field(pattern="^[a-f0-9]{32}$")
    name: SessionName
    alias: str | None
    directory: str
    git_directory_id: tuple[int, int] | None = None
    research: Research
    # Older clients reject unknown context fields. Read early inline claims too.
    existing_workspace: ExistingWorkspace | None = Field(default=None, exclude=True)
    revision: int = Field(default=1, ge=1)
    updated: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())

    @model_validator(mode="after")
    def check_scope(self):
        if (self.version == 2) != (self.scope == "repository"):
            raise ValueError("session version and scope disagree")
        if self.scope == "repository" and (
            self.existing_workspace is not None or self.git_directory_id is None
        ):
            raise ValueError("repository scope requires a verified repository and no single claim")
        return self

    def same_workspace_context(self, current: Session) -> bool:
        """A rename changes only the display name and timestamp, never the checkout."""
        return self.model_copy(update={"name": current.name, "updated": current.updated}) == current

    def info(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "scope": self.scope,
            "alias": self.alias,
            "repository": self.alias or Path(self.directory).name,
            "revision": self.revision,
            "updated_at": self.updated,
        }

    def context(self, repo: ResearchRepository, selection_only: bool = False) -> dict[str, Any]:
        info, research = self.info(), self.research
        verified = research.resolve(repo)
        if selection_only:
            return {**info, **verified}
        experiments = verified.pop("experiments")
        for item in experiments:
            item["branch"] = "experiments/" + item["id"]
        return {
            **info,
            "research": {
                "focus": research.focus,
                "selected": experiments,
                "mode": "multiple"
                if len(experiments) > 1
                else "single"
                if experiments
                else "repository",
                **verified,
            },
        }


class SessionStore:
    def __init__(self):
        self.root = session_root()

    @contextmanager
    def locked(self):
        # Keep long scans outside this lock. Cleanup holds it through the
        # final worktree checks and removal to prevent concurrent adoption.
        try:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with (self.root / ".lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                yield
        except OSError as exc:
            raise InvalidArgumentError("cannot update research session storage") from exc

    def read(self, key: str) -> Session:
        try:
            item = Session.model_validate_json(read_record(self.root, key))
            if item.id != key or not Path(item.directory).is_absolute():
                raise ValueError
            item.research.validate_targets()
            path = self.root / key / "workspace.json"
            if path.is_symlink():
                raise ValueError
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                pass
            else:
                claim = ExistingWorkspace.model_validate_json(data)
                if item.existing_workspace not in (None, claim):
                    raise ValueError
                if item.scope == "repository":
                    raise ValueError("repository session has an unexpected single claim")
                item.existing_workspace = claim
            return item
        except (OSError, ValidationError, ValueError) as exc:
            raise InvalidArgumentError("cannot read saved research session") from exc

    def list(self, *, strict: bool = False) -> list[Session]:
        items = []
        try:
            try:
                folders = list(self.root.iterdir())
            except FileNotFoundError:
                return []
            for folder in folders:
                if not re.fullmatch("[a-f0-9]{32}", folder.name):
                    continue
                try:
                    items.append(self.read(folder.name))
                except InvalidArgumentError as exc:
                    if strict:
                        # Closing leaves unrelated files alone. A leftover folder
                        # without any session records has no ownership to verify.
                        records = {"context.json", "workspace.json", "agent.lock"}
                        if not folder.is_symlink() and records.isdisjoint(os.listdir(folder)):
                            continue
                        raise InvalidArgumentError(
                            f"cannot verify workspace ownership; check saved session {folder.name}"
                        ) from exc
                    # One damaged or concurrently removed session cannot hide the rest.
                    continue
        except OSError as exc:
            raise InvalidArgumentError("cannot list research sessions") from exc
        return sorted(items, key=lambda item: item.updated, reverse=True)

    def save(self, item: Session, *, create=False):
        folder = self.root / item.id
        if create:
            folder.mkdir(mode=0o700)
        if item.existing_workspace and not (folder / "workspace.json").exists():
            # Preserve an early inline claim before rewriting its context.
            self.save_claim(item.id, item.existing_workspace)
        self._write(folder / "context.json", item, exclude={"scope"} if item.version == 1 else None)

    def save_claim(self, key: str, claim: ExistingWorkspace):
        if (self.root / key / "context.json").exists() and self.read(key).scope == "repository":
            raise InvalidArgumentError(
                "Repository sessions do not claim worktrees in this version."
            )
        # Retain the Phase 1.5 representation for ordinary linked checkouts.
        self._write(self.root / key / "workspace.json", claim, exclude_defaults=True)

    @staticmethod
    def _write(path: Path, record: BaseModel, *, exclude_defaults=False, exclude=None):
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            temp = Path(tmp.name)
            try:
                tmp.write(
                    record.model_dump_json(
                        exclude_defaults=exclude_defaults, exclude=exclude
                    ).encode()
                )
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)

    @contextmanager
    def workspace_guard(self, key: str):
        """Serialize checkout, selection changes, attach and close for one session."""
        try:
            fd = os.open(self.root / key, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError as exc:
            raise InvalidArgumentError("unknown or closed research session") from exc
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise InvalidArgumentError("workspace creation in progress; try again") from exc
            yield
        finally:
            os.close(fd)

    def remove_guarded(self, key: str):
        """Caller holds both the session workspace guard and store lock."""
        folder = self.root / key
        (folder / "agent.lock").unlink(missing_ok=True)
        (folder / "context.json").unlink()
        (folder / "workspace.json").unlink(missing_ok=True)
        with suppress(OSError):  # Leave unexpected files alone.
            folder.rmdir()
