"""Persistent research sessions. Only the server's repository allowlist can be used."""

from __future__ import annotations

import asyncio
import secrets
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field

from .branch_workspaces import branch_workspaces
from .errors import InvalidArgumentError
from .models import HEX_PATTERN
from .repository import ResearchRepository
from .session_owner import SessionConflict, ownership, require_detached
from .session_store import MAX_SESSIONS, ExperimentId, Research, Session, SessionName, SessionStore
from .workspace_cleanup import Cleanup, remember_assignment
from .workspace_status import workspace_summaries

Commit = Annotated[str, Field(pattern=HEX_PATTERN.pattern)]


class CreateSession(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: SessionName
    scope: Literal["experiment", "repository"] = "experiment"
    directory: str | None = Field(default=None, max_length=4096)
    research: Research | None = None
    experiment: ExperimentId | None = None
    commit: Commit | None = None


class RenameSession(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: SessionName
    expected_update: str


class CloseSession(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_update: str | None = None
    cleanup_token: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


class RemoveWorkspace(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    path: str | None = None
    confirm_unused: bool = False
    token: str = Field(pattern="^[a-f0-9]{64}$")


class Sessions:
    """Bind persisted coordinates only to the server's allowlisted repositories."""

    def __init__(self, repositories: dict[str, ResearchRepository], configured: bool):
        self.repos = repositories
        self.configured = configured
        self.store = SessionStore()

    @staticmethod
    def _current_repository(repo: ResearchRepository) -> bool:
        # The server keeps its repository objects for the lifetime of the
        # process. Recheck the primary Git directory without running Git while
        # the session lock is held.
        try:
            directory = repo.path / ".git"
            if not directory.is_dir():
                return False
            info = directory.stat()
            return (info.st_dev, info.st_ino) == repo.git_directory_id
        except OSError:
            return False

    def matches(self, item: Session) -> bool:
        repo = self.repos.get(item.alias or "default")
        return (
            self.configured == (item.alias is not None)
            and repo is not None
            and item.directory == str(repo.path.resolve())
            and (
                item.scope != "repository"
                or (
                    item.git_directory_id == repo.git_directory_id
                    and self._current_repository(repo)
                )
            )
        )

    def describe(self, item: Session):
        return {
            **item.info(),
            "ownership": ownership(self.store, item),
            "experiment_count": len(item.research.experiments),
            "pin_count": len(item.research.pinned_excerpts),
        }

    def index(self):
        with self.store.locked():
            return [self.describe(item) for item in self.store.list() if self.matches(item)]

    def workspaces(self, request: Request):
        with self.store.locked():
            alias = request.state.alias
            if "session" in request.query_params:
                item = self.get(request)
                alias = item.alias or "default"
                items = [item]
            else:
                items = None
            sessions = self.store.list(strict=True)
            if items is None:
                items = [
                    item
                    for item in sessions
                    if (item.alias or "default") == alias and self.matches(item)
                ]
        return workspace_summaries(self.store, self.repos[alias], items, sessions)

    def get(self, request: Request) -> Session:
        key = request.query_params.get("session", "")
        item = self.store.read(key)
        if not self.matches(item) or (
            "repo" in request.query_params and request.state.alias != (item.alias or "default")
        ):
            raise InvalidArgumentError("session belongs to a different repository")
        return item

    def context(self, request: Request, selection_only=False):
        item = self.get(request)
        result = item.context(self.repos[item.alias or "default"], selection_only)
        if item.scope == "repository":
            with self.store.locked():
                if self.get(request) != item:
                    raise SessionConflict("Session changed. Refresh context.")
                if not selection_only:
                    result["ownership"] = ownership(self.store, item)
                    result["workspaces"] = []
        return result

    def checked(self, request: Request, expected: str | None) -> Session:
        item = self.get(request)
        if expected is not None and expected != item.updated:
            raise SessionConflict("Session changed. Refresh the list and try again.")
        return item

    def rename(self, request: Request, body: RenameSession):
        name = body.name.strip()
        if not name:
            raise InvalidArgumentError("Choose a non-empty session name.")
        with self.store.locked():
            item = self.checked(request, body.expected_update)
            # Metadata edits must not invalidate another tab's research draft.
            if name != item.name:
                item.name = name
                item.updated = datetime.now(UTC).isoformat()
                self.store.save(item)
            return self.describe(item)

    def cleanup_service(self, repo: ResearchRepository):
        return Cleanup(self.store, repo, tuple(r.path for r in self.repos.values()))

    def cleanup(self, request: Request, body: RemoveWorkspace | None = None):
        if "session" in request.query_params:
            if body:
                raise InvalidArgumentError("remove only closed workspaces here")
            with self.store.locked():
                item = self.get(request)
            return self.cleanup_service(self.repos[item.alias or "default"]).one(item.id, item)
        cleanup = self.cleanup_service(request.state.research_repo)
        if body:
            if body.session is not None and body.path is None and not body.confirm_unused:
                return cleanup.remove(body.session, body.token)
            if body.path is not None and body.session is None and body.confirm_unused:
                return cleanup.remove_unclaimed(body.path, body.token, body.confirm_unused)
            raise InvalidArgumentError("Provide a session or a reviewed path with confirm_unused.")
        return cleanup.preview() + (
            cleanup.preview_unclaimed()
            if request.query_params.get("include_unclaimed") == "true"
            else []
        )

    def close(self, request: Request, body: CloseSession):
        with self.store.locked():
            item = self.checked(request, body.expected_update)
            require_detached(self.store, item)
            if body.cleanup_token is None:
                with self.store.workspace_guard(item.id):
                    remember_assignment(self.store, item)
                    self.store.remove_guarded(item.id)
                return
        if not body.expected_update:
            raise InvalidArgumentError("refresh the session before cleanup")
        cleanup = self.cleanup_service(self.repos[item.alias or "default"])
        cleanup.remove(item.id, body.cleanup_token, item)

    def insert(self, item: Session):
        with self.store.locked():
            if item.scope == "repository" and not self.matches(item):
                raise SessionConflict(
                    "Repository changed. Restart Explorer and verify the checkout."
                )
            if sum(self.matches(item) for item in self.store.list()) >= MAX_SESSIONS:
                raise InvalidArgumentError("close an unused research session first")
            self.store.save(item, create=True)

    def update(self, request: Request, body: Research, revision: int):
        with self.store.locked():
            item = self.get(request)
            if body != item.research:
                if revision != item.revision:
                    raise SessionConflict("Selection changed in another tab. Reopen the session.")
                # A checkout must finish recording its claim against the
                # selection it verified. Fail fast so the tab can retry.
                with self.store.workspace_guard(item.id):
                    item.research = body
                    item.revision += 1
                    item.updated = datetime.now(UTC).isoformat()
                    self.store.save(item)
            return {"revision": item.revision}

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
        if body.scope == "repository" and not self._current_repository(repo):
            raise InvalidArgumentError(
                "Repository scope requires an unchanged primary checkout. "
                "Verify it and restart Explorer."
            )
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
        item = Session(
            version=2 if body.scope == "repository" else 1,
            scope=body.scope,
            id=secrets.token_hex(16),
            name=body.name,
            alias=alias if self.configured else None,
            directory=str(repo.path.resolve()),
            git_directory_id=repo.git_directory_id,
            research=research,
        )
        await asyncio.to_thread(self.insert, item)
        return item


def register_sessions(app: FastAPI, sessions: Sessions) -> None:
    scans = asyncio.Semaphore(2)

    @app.get("/api/explorer/workspaces/branches")
    async def branches(request: Request) -> list[dict[str, Any]]:
        async with scans:
            return await asyncio.to_thread(
                branch_workspaces,
                sessions.store,
                request.state.research_repo,
                tuple(repo.path for repo in sessions.repos.values()),
            )

    @app.get("/api/explorer/workspaces")
    async def workspaces(request: Request) -> dict[str, Any]:
        async with scans:
            return await asyncio.to_thread(sessions.workspaces, request)

    @app.get("/api/explorer/workspaces/cleanup")
    @app.post("/api/explorer/workspaces/cleanup")
    async def cleanup(request: Request, body: RemoveWorkspace | None = None):
        if (request.method == "POST") != (body is not None):
            raise InvalidArgumentError("POST requires a reviewed workspace and GET only previews")
        async with scans:
            return await asyncio.to_thread(sessions.cleanup, request, body)

    @app.get("/api/explorer/sessions")
    async def index() -> list[dict[str, Any]]:
        return await asyncio.to_thread(sessions.index)

    @app.post("/api/explorer/sessions")
    async def create(request: Request, body: CreateSession) -> dict[str, Any]:
        return (await sessions.create(request, body)).info()

    @app.post("/api/explorer/sessions/rename")
    async def rename(request: Request, body: RenameSession) -> dict[str, Any]:
        return await asyncio.to_thread(sessions.rename, request, body)

    @app.post("/api/explorer/sessions/close")
    async def close(request: Request, body: CloseSession) -> dict[str, bool]:
        await asyncio.to_thread(sessions.close, request, body)
        return {"closed": True}

    @app.get("/api/explorer/context")
    async def context(request: Request) -> dict[str, Any]:
        return await asyncio.to_thread(sessions.context, request)

    @app.get("/api/explorer/research")
    async def restore(request: Request) -> dict[str, Any]:
        item = await asyncio.to_thread(sessions.get, request)
        snapshot = item.research
        await asyncio.to_thread(snapshot.resolve, sessions.repos[item.alias or "default"])
        if await asyncio.to_thread(sessions.get, request) != item:
            raise InvalidArgumentError("research session changed, reconnect")
        return {
            **item.info(),
            "research": snapshot.model_dump(exclude_none=True),
        }

    @app.post("/api/explorer/research")
    async def choose(request: Request, body: Research, revision: int) -> dict[str, int]:
        item = await asyncio.to_thread(sessions.get, request)
        body.validate_targets()
        # Resolve everything before replacing a known-good snapshot. Git reads
        # yield to other requests, including close and updates from another tab.
        if body != item.research and revision != item.revision:
            raise SessionConflict("Selection changed in another tab. Reopen the session.")
        await asyncio.to_thread(body.resolve, sessions.repos[item.alias or "default"])
        return await asyncio.to_thread(sessions.update, request, body, revision)
