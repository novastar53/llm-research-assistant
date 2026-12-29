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

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .errors import InvalidArgumentError
from .evidence import Selection
from .models import ID_PATTERN
from .repository import ResearchRepository

ExperimentId = Annotated[str, Field(pattern=ID_PATTERN.pattern)]
SessionName = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f\x7f]+$")]


class Research(Selection):
    focus: ExperimentId | None = None

    def validate_targets(self) -> None:
        super().validate_targets()
        if self.focus is not None and not any(item.id == self.focus for item in self.experiments):
            raise InvalidArgumentError("focus must be in the selection")


class Session(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1]
    id: str = Field(pattern="^[a-f0-9]{32}$")
    name: SessionName
    alias: str | None
    directory: str
    research: Research
    revision: int = Field(default=1, ge=1)
    updated: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())

    def info(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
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
        state = Path(os.environ.get("XDG_STATE_HOME", ""))
        if not state.is_absolute():
            state = Path.home() / ".local/state"
        self.root = state / "scientist/sessions"

    @contextmanager
    def locked(self):
        # Only serialize short read/modify/write operations, never Git reads.
        try:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with (self.root / ".lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                yield
        except OSError as exc:
            raise InvalidArgumentError("cannot update research session storage") from exc

    def read(self, key: str) -> Session:
        folder = self.root / key
        path = folder / "context.json"
        if not re.fullmatch("[a-f0-9]{32}", key) or folder.is_symlink() or path.is_symlink():
            raise InvalidArgumentError("invalid research session")
        try:
            item = Session.model_validate_json(path.read_bytes())
            if item.id != key or not Path(item.directory).is_absolute():
                raise ValueError
            item.research.validate_targets()
            return item
        except FileNotFoundError as exc:
            raise InvalidArgumentError("unknown or closed research session") from exc
        except (OSError, ValidationError, ValueError) as exc:
            raise InvalidArgumentError("cannot read saved research session") from exc

    def list(self) -> list[Session]:
        items = []
        try:
            for folder in self.root.glob("?" * 32):
                try:
                    items.append(self.read(folder.name))
                except InvalidArgumentError:
                    # One damaged or concurrently removed session cannot hide the rest.
                    continue
        except OSError as exc:
            raise InvalidArgumentError("cannot list research sessions") from exc
        return sorted(items, key=lambda item: item.updated, reverse=True)

    def save(self, item: Session, *, create=False):
        folder = self.root / item.id
        if create:
            folder.mkdir(mode=0o700)
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
            temp = Path(tmp.name)
            try:
                tmp.write(item.model_dump_json().encode())
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(temp, folder / "context.json")
            finally:
                temp.unlink(missing_ok=True)

    def remove(self, key: str):
        folder = self.root / key
        (folder / "context.json").unlink()
        with suppress(OSError):  # Leave unexpected files alone.
            folder.rmdir()


def local_context(key: str, selection_only: bool) -> dict:
    item = SessionStore().read(key)
    path = Path(item.directory)
    if path.resolve() != path or not path.is_dir():
        raise InvalidArgumentError("saved research repository is unavailable")
    return item.context(ResearchRepository(path), selection_only)
