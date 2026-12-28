"""One opted-in Explorer tab, with acknowledged, ephemeral navigation events."""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .errors import InvalidArgumentError, ScientistError
from .models import HEX_PATTERN, ID_PATTERN
from .repository import ResearchRepository
from .search import IMAGE_SUFFIXES
from .secret_paths import is_secret_path

ACK_TIMEOUT = 12
ExperimentId = Annotated[str, Field(pattern=ID_PATTERN.pattern)]
Commit = Annotated[str, Field(pattern=HEX_PATTERN.pattern)]
Alias = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")]


class NavigationError(ScientistError):
    code = "navigation_unavailable"


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Show(_Body):
    action: Literal["show"]
    id: ExperimentId
    commit: Commit | None = None


class Open(_Body):
    action: Literal["open"]
    id: ExperimentId
    commit: Commit | None = None
    path: str = Field(min_length=1, max_length=4096)
    line: int | None = Field(default=None, ge=1, le=10_000_000)


class Highlight(_Body):
    action: Literal["highlight"]
    ids: list[ExperimentId] = Field(min_length=1, max_length=256)
    direction: Literal["parents", "children", "ancestors", "descendants", "siblings"] | None = None
    fit: bool = False


class Fit(_Body):
    action: Literal["fit"]
    ids: list[ExperimentId] = Field(default_factory=list, max_length=256)


class Switch(_Body):
    action: Literal["switch"]
    alias: Alias


class View(_Body):
    action: Literal["graph", "clear"]


Command = Annotated[Show | Open | Highlight | Fit | Switch | View, Field(discriminator="action")]


class Receipt(_Body):
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    ok: bool


def validate_target(repo: ResearchRepository, command: Command) -> dict[str, Any]:
    """Resolve exact revisions and enforce the same preview limits as the reader."""
    payload = command.model_dump(exclude_none=True)
    if isinstance(command, (Show, Open)):
        pin = repo.resolve_revision(command.id, commit=command.commit)
        payload["commit"] = pin
        if isinstance(command, Open):
            path = command.path
            if is_secret_path(path) or any(ord(c) < 32 for c in path):
                raise InvalidArgumentError("unsupported navigation path")
            if path.lower().endswith(IMAGE_SUFFIXES):
                if command.line is not None:
                    raise InvalidArgumentError("images cannot specify a line")
                repo.read_binary(command.id, path, commit=pin)
            else:
                text = repo.read_text(command.id, path, commit=pin, reader=True).content
                count = text.count("\n") + int(bool(text) and not text.endswith("\n"))
                if command.line is not None and command.line > count:
                    raise InvalidArgumentError("line outside the selected file")
    if isinstance(command, (Highlight, Fit)) and command.ids:
        if isinstance(command, Highlight) and command.direction and len(command.ids) != 1:
            raise InvalidArgumentError("a traversal requires exactly one starting experiment")
        if not set(command.ids) <= repo.experiment_heads().keys():
            raise InvalidArgumentError("unknown experiment in navigation request")
    return payload


class _Tab:
    def __init__(self, alias: str) -> None:
        self.alias = alias
        self.events: asyncio.Queue[str] = asyncio.Queue(maxsize=1)


class Navigator:
    """All state changes run on the ASGI event loop. No backlog or replay."""

    def __init__(self, repositories: dict[str, ResearchRepository], configured: bool) -> None:
        self.repositories = repositories
        self.configured = configured
        self.tab: _Tab | None = None
        self.request_id: str | None = None
        self.receipt: asyncio.Future[bool] | None = None
        self.destination: str | None = None

    def connect(self, alias: str, resume: str | None = None) -> StreamingResponse:
        if resume is not None:
            # Only a requested repository switch may transfer the active connection.
            if (
                self.destination != alias
                or self.request_id != resume
                or self.receipt is None
                or self.receipt.done()
            ):
                raise NavigationError("expired Explorer switch")
            self.receipt.set_result(True)
        elif self.tab is not None or self.destination is not None:
            raise NavigationError("another tab is already following the agent")
        tab = self.tab = _Tab(alias)
        return StreamingResponse(
            self._stream(tab),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    async def _stream(self, tab: _Tab) -> AsyncIterator[str]:
        try:
            yield ": connected\n\n"
            while self.tab is tab:
                try:
                    data = await asyncio.wait_for(tab.events.get(), timeout=10)
                except TimeoutError:
                    yield ": keepalive\n\n"
                else:
                    if self.tab is tab:
                        yield f"data: {data}\n\n"
        finally:
            if self.tab is tab:
                self.tab = None
                if self.receipt and not self.receipt.done() and self.destination is None:
                    self.receipt.set_result(False)

    def acknowledge(self, alias: str, receipt: Receipt) -> dict[str, bool]:
        if (
            not self.tab
            or self.tab.alias != alias
            or receipt.request_id != self.request_id
            or self.receipt is None
            or self.receipt.done()
            or (self.destination is not None and receipt.ok)
        ):
            raise NavigationError("no matching Explorer command")
        self.receipt.set_result(receipt.ok)
        return {"ok": True}

    async def send(self, command: Command, expected: str | None) -> dict[str, Any]:
        tab = self.tab
        if tab is None:
            raise NavigationError("enable Follow agent in the Explorer tab first")
        if expected is not None and (not self.configured or expected != tab.alias):
            raise NavigationError("the following tab is viewing a different repository")
        if self.request_id:
            raise NavigationError("another navigation command is in progress")
        if isinstance(command, Switch) and (
            not self.configured or command.alias not in self.repositories
        ):
            raise InvalidArgumentError("switch requires a configured repository alias")
        request_id = self.request_id = secrets.token_hex(16)
        try:
            repo = self.repositories[tab.alias]
            payload = await asyncio.to_thread(validate_target, repo, command)
            if tab is not self.tab:
                raise NavigationError("the following tab disconnected")
            if isinstance(command, Switch) and command.alias != tab.alias:
                self.destination = command.alias
            self.receipt = asyncio.get_running_loop().create_future()
            event = {"request_id": request_id, **payload}
            tab.events.put_nowait(json.dumps(event))
            try:
                ok = await asyncio.wait_for(self.receipt, ACK_TIMEOUT)
            except TimeoutError as exc:
                # Retire the connection before accepting another command. A delayed
                # browser must never drain a previous command into a new session.
                if self.tab is tab:
                    self.tab = None
                    if tab.events.empty():
                        tab.events.put_nowait("")
                raise NavigationError("Explorer did not acknowledge navigation in time") from exc
            if not ok:
                raise NavigationError("Explorer disconnected or could not display the target")
            return {
                "ok": True,
                "action": command.action,
                "alias": (self.destination or tab.alias) if self.configured else None,
                "commit": payload.get("commit"),
            }
        finally:
            self.request_id = None
            self.destination = None
            self.receipt = None


def register_navigation(
    app: FastAPI, repositories: dict[str, ResearchRepository], configured: bool
) -> None:
    navigator = Navigator(repositories, configured)

    def scope(request: Request) -> str:
        if configured and "repo" not in request.query_params:
            raise InvalidArgumentError("select a repository alias")
        return request.state.alias

    @app.get("/api/explorer/events")
    async def events(request: Request, resume: str | None = None) -> StreamingResponse:
        if "text/event-stream" not in request.headers.get("accept", ""):
            raise InvalidArgumentError("expected an EventSource connection")
        return navigator.connect(scope(request), resume)

    @app.post("/api/explorer/commands")
    async def send(request: Request, body: Command) -> dict[str, Any]:
        return await navigator.send(body, request.query_params.get("repo"))

    @app.post("/api/explorer/ack")
    async def acknowledge(request: Request, body: Receipt) -> dict[str, bool]:
        return navigator.acknowledge(scope(request), body)
