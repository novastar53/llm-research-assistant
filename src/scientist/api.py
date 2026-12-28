"""Read-only FastAPI backend (spec section 5).

Repository paths are fixed at server startup; no HTTP request can supply a
path, a Git command or any other mutation. Handlers are synchronous so the
blocking Git calls run in FastAPI's threadpool. Bind to loopback: this is a
local trusted-user tool, not a hardened multi-tenant server.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
from datetime import UTC, datetime
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import monitor
from .audit import DEFAULT_INACTIVE_DAYS, audit
from .chat import (
    ChatCancelledError,
    ChatConfig,
    ChatNotConfiguredError,
    ChatProfile,
    ChatProfileInfo,
    ChatRequest,
    ChatResponse,
    ChatStatus,
    run_chat,
)
from .chat_provider import ChatProvider
from .chat_tools import is_secret_path
from .errors import InvalidArgumentError, ScientistError, UnsupportedContentError
from .literature import literature
from .models import HEX_PATTERN, ID_PATTERN, Experiment, ExperimentGraph, FileListing, TextFile
from .navigation import register_navigation
from .repository import MAX_RESULT_BYTES, ResearchRepository
from .search import search
from .timeline import TimelineQuery, timeline

logger = logging.getLogger(__name__)


class SelectedExperiment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=ID_PATTERN.pattern)
    commit: str = Field(pattern=HEX_PATTERN.pattern)


class Excerpt(SelectedExperiment):
    """Half-open UTF-16 offsets, matching DOM ranges in the browser."""

    model_config = ConfigDict(extra="forbid", strict=True)
    path: str = Field(min_length=1, max_length=4096)
    start: int = Field(ge=0, lt=MAX_RESULT_BYTES)
    end: int = Field(gt=0, le=MAX_RESULT_BYTES)

    def validate_target(self, experiments: list[SelectedExperiment]) -> None:
        if not any(e.id == self.id and e.commit == self.commit for e in experiments):
            raise InvalidArgumentError("excerpt must match a selected experiment and commit")
        if is_secret_path(self.path) or any(ord(c) < 32 for c in self.path):
            raise InvalidArgumentError("this file cannot be shared as agent context")
        if not 0 < self.end - self.start <= 16_384:
            raise InvalidArgumentError("select between 1 and 16384 UTF-16 units")

    def resolve(self, repo: ResearchRepository) -> dict[str, Any]:
        # Return only committed source, never a client-supplied quotation or line number.
        source = repo.read_text(self.id, self.path, commit=self.commit, reader=True).content
        data = source.encode("utf-16-le")
        if self.end * 2 > len(data):
            raise InvalidArgumentError("excerpt outside the selected file")
        try:
            prefix = data[: self.start * 2].decode("utf-16-le")
            content = data[self.start * 2 : self.end * 2].decode("utf-16-le")
        except UnicodeDecodeError as exc:
            raise InvalidArgumentError("excerpt splits a Unicode character") from exc
        first = 1 + prefix.count("\n")
        return {
            **self.model_dump(),
            "type": "text",
            "start_line": first,
            "end_line": first + content[:-1].count("\n"),
            "content": content,
        }


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    experiments: list[SelectedExperiment] = Field(max_length=10000)
    excerpt: Excerpt | None = None


def _loopback(request: Request) -> bool:
    try:
        return request.client is not None and ip_address(request.client.host).is_loopback
    except ValueError:
        return False


class ScopedSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=512)
    experiments: list[str] = Field(max_length=10000)


class ExplorerGraph(ExperimentGraph):
    monitor_runs: bool = False
    repository: str
    github_url: str | None = None
    commit_dates: dict[str, str]


def _github_url(repo: ResearchRepository) -> str | None:
    """Expose only canonical GitHub paths, never raw remote URLs or credentials."""
    try:
        remote = repo.remote_url("origin")
    except InvalidArgumentError:
        return None
    match = re.fullmatch(
        r"(?:https://github[.]com/|git@github[.]com:|ssh://git@github[.]com/)"
        r"([a-zA-Z0-9-]+)/([a-zA-Z0-9_.-]+?)(?:[.]git)?/?",
        remote,
    )
    if not match or match[2] in {".", ".."}:
        return None
    return f"https://github.com/{match[1]}/{match[2]}"


def _default_static_dir() -> Path:
    return Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"


#: scientist error code -> HTTP status (spec section 5.1 error table).
_STATUS_BY_CODE: dict[str, int] = {
    "not_found": 404,
    "invalid_argument": 400,
    "navigation_unavailable": 409,
    "invalid_graph": 409,
    "invalid_manifest": 409,
    "ref_conflict": 409,
    "file_too_large": 413,
    "listing_too_large": 413,
    "unsupported_content": 415,
    "unsupported_path": 415,
    "git_timeout": 503,
    "git_error": 500,
    "invalid_repository": 500,
    "internal_error": 500,
    "chat_not_configured": 503,
    "chat_provider_error": 502,
    "chat_timeout": 504,
    "chat_cancelled": 499,
}


def _error_body(code: str, message: str) -> dict[str, dict[str, str]]:
    return {"error": {"code": code, "message": message}}


DEFAULT_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "testserver"})


def _chat_request_guard(request: Request, allowed_hosts: frozenset[str]) -> JSONResponse | None:
    """Block cross-site, simple-request, and DNS-rebinding chat POSTs.

    Runs in middleware before FastAPI parses the request body, because a
    CORS-safelisted ``text/plain`` POST would otherwise be parsed as JSON.
    """
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        return JSONResponse(
            _error_body("unsupported_content", "chat requires Content-Type: application/json"),
            status_code=415,
        )
    host_name = (urlsplit(f"//{request.headers.get('host', '')}").hostname or "").lower()
    if host_name not in allowed_hosts:
        return JSONResponse(
            _error_body("forbidden", f"host {host_name!r} is not allowed for chat requests"),
            status_code=403,
        )
    if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        return JSONResponse(
            _error_body("forbidden", "cross-site chat requests are not allowed"), status_code=403
        )
    origin = request.headers.get("origin")
    if origin:
        origin_name = (urlsplit(origin).hostname or "").lower()
        if origin_name not in allowed_hosts or origin_name != host_name:
            return JSONResponse(
                _error_body("forbidden", "cross-origin chat requests are not allowed"),
                status_code=403,
            )
    return None


def create_app(
    repo_path: str | Path | dict[str, Path],
    *,
    static_dir: str | Path | None = None,
    monitor_runs: bool = False,
    chat_config: ChatConfig | None = None,
    chat_provider: ChatProvider | None = None,
    chat_profiles: list[ChatProfile] | None = None,
    chat_providers: dict[str, ChatProvider] | None = None,
    allowed_hosts: frozenset[str] | set[str] | None = None,
) -> FastAPI:
    """Build the app around a single path or a startup allowlist of research repositories.

    Raises :class:`~scientist.errors.RepositoryError` at startup if the
    configured repository is invalid, so launch failures identify the cause.

    If a built frontend exists (``frontend/dist`` next to ``src/``, or an
    explicit *static_dir*), it is served from the same origin at non-/api
    paths; API routes always take precedence. When *chat_config* is omitted
    or has no model, the copilot endpoints report disabled and the explorer
    remains strictly read-only.
    """
    configured = isinstance(repo_path, dict)
    paths = repo_path if isinstance(repo_path, dict) else {"default": repo_path}
    repositories = {key: ResearchRepository(path) for key, path in paths.items()}
    default = next(iter(repositories))
    app = FastAPI(title="LLM Scientist Explorer")
    if chat_config is not None and chat_profiles is not None:
        raise ValueError("pass either chat_config or chat_profiles, not both")
    profiles: dict[str, ChatProfile] = {}
    if chat_profiles is not None:
        for profile in chat_profiles:
            if profile.id in profiles:
                raise ValueError(f"duplicate chat profile id: {profile.id!r}")
            profiles[profile.id] = profile
    elif chat_config is not None and chat_config.model:
        default_profile = ChatProfile(
            id="default",
            label=chat_config.model,
            config=chat_config,
        )
        profiles[default_profile.id] = default_profile
    default_profile_id = next(iter(profiles), None)
    app.state.repo = repositories[default]
    app.state.chat_config = chat_config
    app.state.chat_profiles = profiles
    hosts = (
        DEFAULT_ALLOWED_HOSTS
        if allowed_hosts is None
        else frozenset(host.lower() for host in allowed_hosts)
    )
    dist = Path(static_dir) if static_dir is not None else _default_static_dir()

    inspection = threading.Lock()
    run_caches = {repo.path: monitor.RunCache() for repo in repositories.values()}
    searching = threading.Lock()
    scanning = threading.Lock()
    auditing = threading.Lock()
    history_lock = threading.Lock()

    # One active selection per single-user server. Assign the request order
    # before parsing so an older, slower request cannot overwrite a newer one.
    selection: tuple[int, str, Selection, str] | None = None
    order = 0

    @app.middleware("http")
    async def explorer_guard(request: Request, call_next: Any) -> Any:
        nonlocal order
        sharing = request.url.path.rstrip("/") == "/api/selection"
        monitoring = bool(re.fullmatch(r"/api/(?:experiments/[^/]+/)?runs/?", request.url.path))
        local_scan = request.url.path.rstrip("/") in {
            "/api/search",
            "/api/literature",
            "/api/audit",
            "/api/timeline",
        }
        navigating = request.url.path.startswith("/api/explorer/")
        if navigating:
            if not _loopback(request):
                return JSONResponse(_error_body("forbidden", "loopback clients only"), 403)
            if request.url.path.rstrip("/") == "/api/explorer/commands" and (
                request.headers.get("x-scientist-explorer") != "1"
                or "origin" in request.headers
                or "sec-fetch-site" in request.headers
            ):
                return JSONResponse(_error_body("forbidden", "use scientist explorer"), 403)
        if sharing or monitoring or local_scan or navigating:
            origin = request.headers.get("origin")
            if (
                request.url.hostname not in hosts
                or (origin and origin != f"{request.url.scheme}://{request.url.netloc}")
                or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
            ):
                return JSONResponse(_error_body("forbidden", "local requests only"), 403)
            if request.method == "POST":
                media = request.headers.get("content-type", "").partition(";")[0]
                if media.strip().lower() != "application/json":
                    return JSONResponse(_error_body("unsupported_content", "expected JSON"), 415)
            if sharing:
                order += 1
                request.state.order = order
        if request.method == "POST" and request.url.path == "/api/chat":
            rejected = _chat_request_guard(request, hosts)
            if rejected is not None:
                rejected.headers["Cache-Control"] = "no-store"
                return rejected
        if request.url.path.startswith("/api/"):
            aliases = request.query_params.getlist("repo")
            alias = aliases[0] if aliases else default
            if len(aliases) > 1 or alias not in repositories:
                return JSONResponse(
                    _error_body("not_found", "unknown repository"),
                    status_code=404,
                    headers={"Cache-Control": "no-store"},
                )
            request.state.alias = alias
            request.state.research_repo = repositories[alias]
        response = await call_next(request)
        # Spec requires no-store for /api; static assets get it too so a
        # browser can never show a stale SPA build after a rebuild.
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ScientistError)
    async def scientist_error_handler(request: Request, exc: ScientistError) -> JSONResponse:
        return JSONResponse(
            _error_body(exc.code, exc.message),
            status_code=_STATUS_BY_CODE.get(exc.code, 500),
        )

    @app.get("/api/chat/status", response_model=ChatStatus)
    def chat_status() -> ChatStatus:
        if default_profile_id is None:
            return ChatStatus(enabled=False, error=None)
        default_cfg = profiles[default_profile_id].config
        return ChatStatus(
            enabled=True,
            model=default_cfg.model,
            base_url=default_cfg.base_url,
            destination=default_cfg.destination,
            allow_hosted=default_cfg.allow_hosted,
            max_steps=default_cfg.max_steps,
            active_profile=default_profile_id,
            profiles=[
                ChatProfileInfo(
                    id=profile.id,
                    label=profile.label,
                    model=profile.config.model or "",
                    base_url=profile.config.base_url,
                    destination=profile.config.destination,
                )
                for profile in profiles.values()
            ],
        )

    @app.post("/api/chat", response_model=ChatResponse)
    async def post_chat(request: Request, body: ChatRequest) -> ChatResponse:
        profile_id = body.profile or default_profile_id
        if profile_id is None or profile_id not in profiles:
            if not profiles:
                raise ChatNotConfiguredError(
                    "chat is not configured; restart with scientist serve --chat --chat-model MODEL"
                )
            raise InvalidArgumentError(f"unknown chat profile {body.profile!r}")
        active_config = profiles[profile_id].config
        active_provider = (chat_providers or {}).get(profile_id) or chat_provider or None
        cancel_event = threading.Event()
        worker = asyncio.create_task(
            asyncio.to_thread(
                run_chat,
                request.state.research_repo,
                active_config,
                body,
                provider=active_provider,
                cancel_event=cancel_event,
            )
        )
        try:
            while True:
                done, _ = await asyncio.wait({worker}, timeout=0.1)
                if done:
                    return worker.result()
                if await request.is_disconnected():
                    cancel_event.set()
                    worker.add_done_callback(
                        lambda finished: finished.exception() if not finished.cancelled() else None
                    )
                    raise ChatCancelledError("client disconnected; chat request cancelled")
        except BaseException:
            cancel_event.set()
            raise

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {403: "forbidden", 415: "unsupported_content", 429: "busy"}.get(
            exc.status_code, "not_found"
        )
        return JSONResponse(
            _error_body(code, str(exc.detail)),
            status_code=exc.status_code,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details = "; ".join(
            f"{'/'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors()
        )
        return JSONResponse(
            _error_body("validation_error", f"invalid request parameters: {details}"),
            status_code=422,
        )

    @app.exception_handler(Exception)
    async def internal_error_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error while serving %s %s", request.method, request.url.path)
        return JSONResponse(
            _error_body("internal_error", "an unexpected internal error occurred"),
            status_code=500,
        )

    register_navigation(app, repositories, configured)

    @app.get("/api/repositories")
    def list_repositories() -> list[str]:
        return list(repositories) if configured else []

    @app.get("/api/heads")
    def heads(request: Request) -> dict[str, str]:
        return request.state.research_repo.experiment_heads()

    @app.post("/api/selection")
    async def share(request: Request, body: Selection) -> dict[str, bool]:
        nonlocal selection
        if configured and "repo" not in request.query_params:
            raise InvalidArgumentError("select a repository alias")
        if len({item.id for item in body.experiments}) != len(body.experiments):
            raise InvalidArgumentError("duplicate experiment")
        if body.excerpt:
            if not _loopback(request):
                raise InvalidArgumentError("text selection requires a local Explorer")
            body.excerpt.validate_target(body.experiments)
        if selection is None or request.state.order > selection[0]:
            updated = datetime.now(UTC).isoformat()
            selection = (request.state.order, request.state.alias, body, updated)
        return {"ok": True}

    @app.get("/api/selection")
    def read_selection(request: Request) -> dict[str, Any]:
        snapshot = selection
        if snapshot is None:
            raise InvalidArgumentError("no Explorer selection has been shared")
        _, alias, body, updated = snapshot
        if "repo" in request.query_params and alias != request.state.alias:
            raise InvalidArgumentError("selection belongs to another repository")
        repo = repositories[alias]
        # Recheck against Git at read time. Never silently substitute a newer tip.
        result = body.model_dump(exclude_none=True)
        if body.excerpt:
            if not _loopback(request):
                raise InvalidArgumentError("text selection requires a local Explorer")
            result["excerpt"] = body.excerpt.resolve(repo)
        for item in body.experiments:
            if not body.excerpt or item.id != body.excerpt.id:
                repo.resolve_revision(item.id, commit=item.commit)
        return {
            "repository": alias if configured else repo.path.resolve().name,
            "alias": alias if configured else None,
            "updated_at": updated,
            **result,
        }

    def perform_search(
        request: Request, q: str, limit: int, ids: set[str] | None = None
    ) -> JSONResponse:
        if not searching.acquire(blocking=False):
            return JSONResponse(_error_body("busy", "Search busy. Retry soon."), 429)
        try:
            alias = request.state.alias if configured else None
            repo = request.state.research_repo
            return JSONResponse(search(repo, q, limit=limit, alias=alias, experiment_ids=ids))
        finally:
            searching.release()

    @app.get("/api/search")
    def search_files(request: Request, q: str, limit: int = 100) -> JSONResponse:
        return perform_search(request, q, limit)

    @app.post("/api/search")
    def scoped_search(request: Request, body: ScopedSearch) -> JSONResponse:
        # A graph selection can exceed practical URL limits. IDs only narrow
        # the visible experiments and are never used as Git arguments.
        return perform_search(request, body.query, 100, set(body.experiments))

    @app.post("/api/timeline")
    def get_timeline(request: Request, body: TimelineQuery) -> JSONResponse:
        if not history_lock.acquire(blocking=False):
            return JSONResponse(_error_body("busy", "Timeline busy. Retry soon."), 429)
        try:
            return JSONResponse(timeline(request.state.research_repo, body))
        finally:
            history_lock.release()

    @app.get("/api/audit")
    def get_audit(
        request: Request, inactive_days: int = DEFAULT_INACTIVE_DAYS, include_runs: bool = False
    ) -> JSONResponse:
        if include_runs and not monitor_runs:
            return JSONResponse(_error_body("disabled", "Run monitoring is disabled"), 404)
        if include_runs and request.headers.get("x-scientist-monitor") != "1":
            return JSONResponse(_error_body("forbidden", "Explicit monitoring required"), 403)
        if not auditing.acquire(blocking=False):
            return JSONResponse(_error_body("busy", "Health audit busy. Retry soon."), 429)
        try:
            alias = request.state.alias if configured else None
            repo = request.state.research_repo

            def read_runs():
                if not inspection.acquire(blocking=False):
                    raise StarletteHTTPException(429, "Another run check is in progress")
                try:
                    return run_caches[repo.path].read(repo.path, None, [])
                finally:
                    inspection.release()

            return JSONResponse(
                audit(
                    repo,
                    alias,
                    inactive_days=inactive_days,
                    read_runs=read_runs if include_runs else None,
                )
            )
        finally:
            auditing.release()

    @app.get("/api/literature")
    def get_literature(request: Request) -> JSONResponse:
        if not scanning.acquire(blocking=False):
            return JSONResponse(_error_body("busy", "Literature scan busy. Retry soon."), 429)
        try:
            alias = request.state.alias if configured else None
            return JSONResponse(literature(request.state.research_repo, alias))
        finally:
            scanning.release()

    @app.get("/api/experiments/{experiment_id}/file/pdf")
    def download_pdf(request: Request, experiment_id: str, path: str, commit: str) -> Response:
        if not path.lower().endswith(".pdf"):
            raise UnsupportedContentError("Expected a committed PDF")
        repo: ResearchRepository = request.state.research_repo
        data = repo.read_binary(experiment_id, path, commit=commit)
        if not data.startswith(b"%PDF-"):
            raise UnsupportedContentError("Expected a PDF file")
        return Response(
            content=data,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": 'attachment; filename="paper.pdf"',
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox; default-src 'none'",
            },
        )

    @app.get("/api/graph")
    def get_graph(request: Request) -> ExplorerGraph:
        repo: ResearchRepository = request.state.research_repo
        graph = repo.get_graph()
        return ExplorerGraph(
            monitor_runs=monitor_runs,
            repository=repo.path.resolve().name,
            github_url=_github_url(repo),
            commit_dates=repo.commit_dates(graph),
            nodes=graph.nodes,
            edges=graph.edges,
        )

    @app.get("/api/runs")
    def dashboard(request: Request) -> JSONResponse:
        return inspect_runs(request, None)

    @app.get("/api/experiments/{experiment_id}/runs")
    def get_runs(request: Request, experiment_id: str) -> JSONResponse:
        return inspect_runs(request, experiment_id)

    def inspect_runs(request: Request, experiment_id: str | None) -> JSONResponse:
        if not monitor_runs:
            return JSONResponse(_error_body("disabled", "Run monitoring is disabled"), 404)
        if request.headers.get("x-scientist-monitor") != "1":
            return JSONResponse(_error_body("forbidden", "Use the Explorer Runs panel"), 403)
        if not inspection.acquire(blocking=False):
            return JSONResponse(_error_body("busy", "Another run check is in progress"), 429)
        try:
            path = request.state.research_repo.path
            recheck = request.query_params.getlist("recheck")
            return JSONResponse(run_caches[path].read(path, experiment_id, recheck))
        except ScientistError:
            return JSONResponse(
                _error_body("unavailable", "Check rex v0.1.0, Git origin and worker access"), 503
            )
        finally:
            inspection.release()

    @app.get("/api/experiments/{experiment_id}/commits")
    def list_commits(request: Request, experiment_id: str) -> list[dict[str, str]]:
        repo: ResearchRepository = request.state.research_repo
        return repo.list_commits(experiment_id)

    @app.get("/api/experiments/{experiment_id}", response_model=Experiment)
    def get_experiment(request: Request, experiment_id: str) -> Experiment:
        repo: ResearchRepository = request.state.research_repo
        return repo.get_experiment(experiment_id)

    @app.get("/api/experiments/{experiment_id}/files", response_model=FileListing)
    def list_files(request: Request, experiment_id: str, commit: str | None = None) -> FileListing:
        repo: ResearchRepository = request.state.research_repo
        resolved = repo.resolve_revision(experiment_id, commit=commit)
        return FileListing(commit=resolved, files=repo.list_files(experiment_id, commit=resolved))

    @app.get("/api/experiments/{experiment_id}/file", response_model=TextFile)
    def read_file(
        request: Request,
        experiment_id: str,
        path: str,
        commit: str | None = None,
        reader: bool = False,
    ) -> TextFile:
        repo: ResearchRepository = request.state.research_repo
        return repo.read_text(experiment_id, path, commit=commit, reader=reader)

    #: Raster formats served inline. SVG is deliberately absent: it can carry
    #: script and must never be served from the API origin.
    _IMAGE_MEDIA_TYPES = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
    }

    @app.get("/api/experiments/{experiment_id}/file/raw")
    def read_file_raw(
        request: Request, experiment_id: str, path: str, commit: str | None = None
    ) -> Response:
        repo: ResearchRepository = request.state.research_repo
        media_type = _IMAGE_MEDIA_TYPES.get(Path(path).suffix.lower())
        if media_type is None:
            raise UnsupportedContentError(
                f"inline preview supports PNG, JPEG, GIF and WebP only; "
                f"{Path(path).suffix or 'this file'} is not served inline"
            )
        data = repo.read_binary(experiment_id, path, commit=commit)
        return Response(
            content=data,
            media_type=media_type,
            headers={
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'",
            },
        )

    # Mount last: API routes above always take precedence over the SPA. A
    # catch-all mount registered earlier would swallow /api/* requests.
    if dist.is_dir():
        from fastapi.staticfiles import StaticFiles

        if configured:

            @app.get("/")
            def start() -> Response:
                return RedirectResponse(f"/repos/{default}")

            @app.get("/repos/{alias}")
            @app.get("/repos/{alias}/experiments/{experiment_id}")
            def workspace(alias: str, experiment_id: str | None = None) -> Response:
                if alias not in repositories:
                    return JSONResponse(
                        _error_body("not_found", "unknown repository"), status_code=404
                    )
                return FileResponse(dist / "index.html")
        else:

            @app.get("/experiments/{experiment_id}")
            def experiment_page(experiment_id: str) -> Response:
                return FileResponse(dist / "index.html")

        app.mount("/", StaticFiles(directory=dist, html=True), name="frontend")

    return app
