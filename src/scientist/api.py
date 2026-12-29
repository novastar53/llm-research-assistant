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

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import monitor
from .audit import DEFAULT_INACTIVE_DAYS, audit, tip_cache
from .canvas import CanvasQuery, canvas, github_url
from .errors import InvalidArgumentError, ScientistError, UnsupportedContentError
from .evidence import IMAGE_MEDIA_TYPES, Selection
from .graph_cache import GraphCache
from .literature import literature
from .models import Experiment, ExperimentGraph, FileListing, TextFile
from .navigation import register_navigation
from .repository import ResearchRepository
from .search import search
from .sessions import Sessions, register_sessions
from .timeline import TimelineQuery, timeline, walk_cache

logger = logging.getLogger(__name__)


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
}


def _error_body(code: str, message: str) -> dict[str, dict[str, str]]:
    return {"error": {"code": code, "message": message}}


DEFAULT_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "testserver"})


def create_app(
    repo_path: str | Path | dict[str, Path],
    *,
    static_dir: str | Path | None = None,
    monitor_runs: bool = False,
    run_caches: monitor.RunCaches | None = None,
    allowed_hosts: frozenset[str] | set[str] | None = None,
) -> FastAPI:
    """Build the app around a single path or a startup allowlist of research repositories.

    Raises :class:`~scientist.errors.RepositoryError` at startup if the
    configured repository is invalid, so launch failures identify the cause.

    If a built frontend exists (``frontend/dist`` next to ``src/``, or an
    explicit *static_dir*), it is served from the same origin at non-/api
    paths; API routes always take precedence.
    """
    configured = isinstance(repo_path, dict)
    paths = repo_path if isinstance(repo_path, dict) else {"default": repo_path}
    graph_cache = GraphCache()
    repositories = {
        key: ResearchRepository(path, graph_cache=graph_cache) for key, path in paths.items()
    }
    default = next(iter(repositories))
    app = FastAPI(title="LLM Scientist Explorer")
    app.state.repo = repositories[default]
    hosts = (
        DEFAULT_ALLOWED_HOSTS
        if allowed_hosts is None
        else frozenset(host.lower() for host in allowed_hosts)
    )
    dist = Path(static_dir) if static_dir is not None else _default_static_dir()

    run_caches = run_caches or monitor.RunCaches()
    inspection = run_caches.inspection
    sampling = threading.Lock()
    billing = threading.Lock()

    def expire_idle() -> None:
        # Piggyback on graph activity. No timer, worker queries or Git reads.
        graph_cache.expire()
        run_caches.expire()
        tip_cache.expire()
        walk_cache.expire()

    searching = threading.Lock()
    scanning = threading.Lock()
    auditing = threading.Lock()
    composing = threading.Lock()
    history_lock = threading.Lock()

    # One active selection per single-user server. Assign the request order
    # before parsing so an older, slower request cannot overwrite a newer one.
    selection: tuple[int, str, Selection, str] | None = None
    order = 0

    @app.middleware("http")
    async def explorer_guard(request: Request, call_next: Any) -> Any:
        nonlocal order
        sharing = request.url.path.rstrip("/") == "/api/selection"
        monitoring = bool(
            re.fullmatch(
                r"/api/(?:experiments/[^/]+/)?runs(?:/costs|/[^/]+/progress)?/?", request.url.path
            )
        )
        local_scan = request.url.path.rstrip("/") in {
            "/api/search",
            "/api/canvas",
            "/api/literature",
            "/api/audit",
            "/api/timeline",
        }
        navigating = request.url.path.startswith("/api/explorer/")
        if "session" in request.query_params and (sharing or navigating):
            if len(request.query_params.getlist("session")) != 1 or not re.fullmatch(
                r"[a-f0-9]{32}", request.query_params["session"]
            ):
                return JSONResponse(
                    _error_body("invalid_argument", "invalid research session"), 400
                )
            navigating = True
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
            if sharing or navigating:
                order += 1
                request.state.order = order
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

    sessions = Sessions(repositories, configured)
    register_sessions(app, sessions)
    register_navigation(app, repositories, configured, sessions)

    @app.get("/api/repositories")
    def list_repositories() -> list[str]:
        return list(repositories) if configured else []

    @app.post("/api/canvas")
    def shared_canvas(body: CanvasQuery) -> JSONResponse:
        if not composing.acquire(blocking=False):
            return JSONResponse(_error_body("busy", "Canvas busy. Retry soon."), 429)
        try:
            expire_idle()
            return JSONResponse(canvas(repositories, body.aliases))
        finally:
            composing.release()

    @app.get("/api/heads")
    def heads(request: Request) -> dict[str, str]:
        expire_idle()
        return request.state.research_repo.experiment_heads()

    @app.post("/api/selection")
    async def share(request: Request, body: Selection) -> dict[str, bool]:
        nonlocal selection
        if "session" in request.query_params:
            raise InvalidArgumentError("use the session research endpoint")
        if configured and "repo" not in request.query_params:
            raise InvalidArgumentError("select a repository alias")
        if (body.excerpt or body.pinned_excerpts) and not _loopback(request):
            raise InvalidArgumentError("sharing evidence requires a local Explorer")
        body.validate_targets()
        if selection is None or request.state.order > selection[0]:
            updated = datetime.now(UTC).isoformat()
            selection = (request.state.order, request.state.alias, body, updated)
        return {"ok": True}

    @app.get("/api/selection")
    async def read_selection(request: Request) -> dict[str, Any]:
        if "session" in request.query_params:
            return await sessions.get(request).context(selection_only=True)
        return await asyncio.to_thread(legacy_selection, request)

    def legacy_selection(request: Request) -> dict[str, Any]:
        snapshot = selection
        if snapshot is None:
            raise InvalidArgumentError("no Explorer selection has been shared")
        _, alias, body, updated = snapshot
        if "repo" in request.query_params and alias != request.state.alias:
            raise InvalidArgumentError("selection belongs to another repository")
        repo = repositories[alias]
        # Recheck against Git at read time. Never silently substitute a newer tip.
        if (body.excerpt or body.pinned_excerpts) and not _loopback(request):
            raise InvalidArgumentError("sharing evidence requires a local Explorer")
        return {
            "repository": alias if configured else repo.path.resolve().name,
            "alias": alias if configured else None,
            "updated_at": updated,
            **body.resolve(repo),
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
                    return run_caches.read(repo.path, None, [])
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
        expire_idle()
        repo: ResearchRepository = request.state.research_repo
        graph = repo.get_graph()
        return ExplorerGraph(
            monitor_runs=monitor_runs,
            repository=repo.path.resolve().name,
            github_url=github_url(repo),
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

    @app.get("/api/runs/costs")
    def costs(request: Request) -> JSONResponse:
        return inspect_runs(request, None, costs=True)

    @app.get("/api/runs/{run_id}/progress")
    def progress(request: Request, run_id: str) -> JSONResponse:
        return inspect_runs(request, None, run_id=run_id)

    def inspect_runs(
        request: Request, experiment_id: str | None, *, costs=False, run_id=None
    ) -> JSONResponse:
        if not monitor_runs:
            return JSONResponse(_error_body("disabled", "Run monitoring is disabled"), 404)
        if request.headers.get("x-scientist-monitor") != "1":
            return JSONResponse(_error_body("forbidden", "Use the Explorer Runs panel"), 403)
        lock = billing if costs else sampling if run_id is not None else inspection
        if not lock.acquire(blocking=False):
            return JSONResponse(_error_body("busy", "Another run check is in progress"), 429)
        try:
            path = request.state.research_repo.path
            if costs:
                from . import runner
                from .costs import report

                identity = runner._repository_identity(
                    request.state.research_repo.remote_url("origin")
                )
                return JSONResponse(report(Path.home() / ".local/state/scientist/runpod", identity))
            if run_id is not None:
                from .progress import read

                return JSONResponse(read(path, run_id))
            recheck = request.query_params.getlist("recheck")
            return JSONResponse(run_caches.read(path, experiment_id, recheck))
        except ScientistError:
            return JSONResponse(
                _error_body("unavailable", "Check rex version, Git origin and worker access"), 503
            )
        finally:
            lock.release()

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

    @app.get("/api/experiments/{experiment_id}/file/raw")
    def read_file_raw(
        request: Request, experiment_id: str, path: str, commit: str | None = None
    ) -> Response:
        repo: ResearchRepository = request.state.research_repo
        media_type = IMAGE_MEDIA_TYPES.get(Path(path).suffix.lower())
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
