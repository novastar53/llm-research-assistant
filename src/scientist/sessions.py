"""Process-local research sessions. Only the server's repository allowlist can be used."""

from __future__ import annotations

import asyncio
import secrets
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field

from .errors import InvalidArgumentError
from .evidence import Selection
from .navigation import Commit, ExperimentId, Navigator
from .repository import ResearchRepository

MAX_SESSIONS = 64
IDLE_SECONDS = 24 * 3600


class Research(Selection):
    focus: ExperimentId | None = None

    def validate_targets(self) -> None:
        super().validate_targets()
        if self.focus is not None and not any(item.id == self.focus for item in self.experiments):
            raise InvalidArgumentError("focus must be in the selection")


class CreateSession(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f\x7f]+$")
    directory: str | None = Field(default=None, max_length=4096)
    research: Research | None = None
    experiment: ExperimentId | None = None
    commit: Commit | None = None


def now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class Session:
    id: str
    name: str
    alias: str
    repo: ResearchRepository
    research: Research
    navigator: Navigator
    revision: int = 1
    updated: str = field(default_factory=now)
    touched: float = field(default_factory=time.monotonic)
    order: int = 0
    view_order: int = 0
    view: dict[str, Any] | None = None

    @property
    def configured_alias(self) -> str | None:
        return self.alias if self.navigator.configured else None

    def info(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "alias": self.configured_alias,
            "repository": self.configured_alias or self.repo.path.resolve().name,
            "revision": self.revision,
            "updated_at": self.updated,
            "following": self.navigator.tab is not None,
        }

    def display(self) -> dict[str, Any]:
        if self.view:
            return {"initiated_by": "agent", **self.view}
        focus = self.research.focus
        pin = next((e.commit for e in self.research.experiments if e.id == focus), None)
        return {"initiated_by": "user", "id": focus, "commit": pin}

    async def context(self, selection_only: bool = False) -> dict[str, Any]:
        # Snapshot before yielding. Never substitute branch tips for stale pins.
        info, research, view = self.info(), self.research, self.display()
        verified = await asyncio.to_thread(research.resolve, self.repo)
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
            "view": view,
        }


class Sessions:
    """All mutations happen on the ASGI loop. No shared fallback for unknown IDs."""

    def __init__(self, repositories: dict[str, ResearchRepository], configured: bool):
        self.repos = repositories
        self.configured = configured
        self.items: dict[str, Session] = {}

    def expire(self) -> None:
        cutoff = time.monotonic() - IDLE_SECONDS
        for key, item in list(self.items.items()):
            if item.touched < cutoff and item.navigator.tab is None:
                del self.items[key]

    def get(self, request: Request) -> Session:
        self.expire()
        ids = request.query_params.getlist("session")
        item = self.items.get(ids[0]) if len(ids) == 1 else None
        if item is None:
            raise InvalidArgumentError("unknown or expired research session")
        if "repo" in request.query_params and request.state.alias != item.alias:
            raise InvalidArgumentError("session belongs to a different repository")
        item.touched = time.monotonic()
        return item

    async def create(self, request: Request, body: CreateSession) -> Session:
        alias = request.state.alias
        if body.directory is not None:
            # Match an independently launched client's cwd, never open a supplied path.
            matches = [
                k for k, repo in self.repos.items() if str(repo.path.resolve()) == body.directory
            ]
            if len(matches) != 1 or ("repo" in request.query_params and alias != matches[0]):
                raise InvalidArgumentError("no unique matching repository, specify --repo @alias")
            alias = matches[0]
        elif self.configured and "repo" not in request.query_params:
            raise InvalidArgumentError("select a repository alias")
        repo = self.repos[alias]
        research = body.research or Research(experiments=[])
        if body.experiment:
            if body.research is not None:
                raise InvalidArgumentError("choose a selection or an experiment")
            sha = await asyncio.to_thread(
                repo.resolve_revision, body.experiment, commit=body.commit
            )
            research = Research.model_validate(
                {"experiments": [{"id": body.experiment, "commit": sha}], "focus": body.experiment}
            )
        elif body.commit:
            raise InvalidArgumentError("a revision requires an experiment")
        research.validate_targets()
        await asyncio.to_thread(research.resolve, repo)
        self.expire()
        if len(self.items) >= MAX_SESSIONS:
            raise InvalidArgumentError("close an unused research session first")
        key = secrets.token_hex(16)
        item = Session(
            key, body.name, alias, repo, research, Navigator(self.repos, self.configured)
        )
        self.items[key] = item
        return item


def register_sessions(app: FastAPI, sessions: Sessions) -> None:
    @app.get("/api/explorer/sessions")
    async def index() -> list[dict[str, Any]]:
        sessions.expire()
        return [s.info() for s in sessions.items.values()]

    @app.post("/api/explorer/sessions")
    async def create(request: Request, body: CreateSession) -> dict[str, Any]:
        return (await sessions.create(request, body)).info()

    @app.post("/api/explorer/sessions/close")
    async def close(request: Request) -> dict[str, bool]:
        item = sessions.get(request)
        item.navigator.disconnect()
        del sessions.items[item.id]
        return {"closed": True}

    @app.get("/api/explorer/context")
    async def context(request: Request) -> dict[str, Any]:
        return await sessions.get(request).context()

    @app.get("/api/explorer/research")
    async def restore(request: Request) -> dict[str, Any]:
        item = sessions.get(request)
        snapshot = item.research
        await asyncio.to_thread(snapshot.resolve, item.repo)
        if sessions.get(request) is not item or snapshot is not item.research:
            raise InvalidArgumentError("research session changed, reconnect")
        return {
            **item.info(),
            "research": snapshot.model_dump(exclude_none=True),
            "view": item.display(),
        }

    @app.post("/api/explorer/research")
    async def choose(request: Request, body: Research) -> dict[str, bool]:
        item = sessions.get(request)
        body.validate_targets()
        if request.state.order > item.order:
            item.order = request.state.order
            if body != item.research:
                item.revision += 1
                item.updated = now()
                item.research = body
                item.view = None
        return {"ok": True}

    @app.post("/api/explorer/return")
    async def restore_view(request: Request) -> dict[str, bool]:
        item = sessions.get(request)
        if request.state.order > item.view_order:
            item.view_order = request.state.order
            item.view = None
        return {"ok": True}
