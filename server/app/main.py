"""FastAPI application entrypoint, middleware, REST v1 routes, worker, and MCP mount."""

import logging
import signal
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from types import FrameType
from typing import cast

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from mcp.server.mcpserver import MCPServer
from sqlalchemy import text
from starlette.middleware.sessions import SessionMiddleware
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.v1 import router as v1_router
from app.auth.rate_limit import IPRateLimitMiddleware, reset_rate_limiter
from app.auth.session import SESSION_COOKIE_NAME, SESSION_MAX_AGE_SECONDS
from app.config import get_provider_health_names, get_settings, validate_startup_settings
from app.console import CONSOLE_STATIC_DIR, console_router
from app.db import (
    MIN_PGVECTOR_VERSION,
    get_engine,
    get_session_factory,
    parse_pgvector_version,
    verify_embedding_schema_dim,
    verify_pgvector_version,
)
from app.errors import RequestBodyLimitMiddleware, register_exception_handlers
from app.mcp_server.auth import MCPBearerAuthMiddleware
from app.mcp_server.server import create_mcp_http_app, create_mcp_server
from app.memory.worker import BackgroundIngestWorker
from app.providers.factory import close_cached_provider, get_cached_provider

logger = logging.getLogger("app.request")
_OAUTH_DISCOVERY_PATHS: frozenset[str] = frozenset(
    {
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-protected-resource/mcp",
    }
)


class RequestLoggingMiddleware:
    """Emit one redacted structured log line per HTTP request without body or auth headers."""

    def __init__(self, app: ASGIApp) -> None:
        """Store wrapped ASGI application."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Log method, path, HTTP status, key_id, and duration_ms on completion."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        start = time.perf_counter()
        status_code: int | None = None

        async def tracked_send(message: Message) -> None:
            nonlocal status_code
            if message.get("type") == "http.response.start":
                raw_status = message.get("status")
                if isinstance(raw_status, int):
                    status_code = raw_status
            await send(message)

        try:
            await self.app(scope, receive, tracked_send)
        finally:
            duration_ms = (time.perf_counter() - start) * 1000.0
            state = scope.get("state")
            key_id = state.get("cairn_key_id") if isinstance(state, dict) else None
            method = scope.get("method", "-")
            path = scope.get("path", "-")
            resolved_status = status_code if status_code is not None else 500
            log_fn = (
                logger.debug
                if resolved_status == 404 and path in _OAUTH_DISCOVERY_PATHS
                else logger.info
            )
            log_fn(
                "http_request method=%s path=%s status=%d key_id=%s duration_ms=%.2f",
                method,
                path,
                resolved_status,
                key_id if isinstance(key_id, str) and key_id else "-",
                duration_ms,
            )


@contextmanager
def _sigterm_worker_stop(
    worker: BackgroundIngestWorker | None,
    *,
    grace_seconds: float,
) -> Iterator[None]:
    """Stop the background worker immediately on main-thread SIGTERM, then chain handler."""
    if worker is None or threading.current_thread() is not threading.main_thread():
        yield
        return

    previous_handler = signal.getsignal(signal.SIGTERM)

    def _handle_sigterm(signum: int, frame: FrameType | None) -> None:
        worker.stop(timeout=grace_seconds)
        if callable(previous_handler):
            previous_handler(signum, frame)
        elif previous_handler == signal.SIG_DFL:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            signal.raise_signal(signum)

    signal.signal(signal.SIGTERM, _handle_sigterm)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous_handler)


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Validate startup settings, Postgres extensions/schema, provider, worker, and MCP."""
    settings = get_settings()
    validate_startup_settings(settings)
    engine = get_engine()
    verify_pgvector_version(engine)
    verify_embedding_schema_dim(engine, settings.EMBED_DIM)
    provider = get_cached_provider()
    worker: BackgroundIngestWorker | None = None
    if settings.ENABLE_INGEST_WORKER:
        worker = BackgroundIngestWorker(
            session_factory=get_session_factory(),
            provider=provider,
            daily_cap=settings.EXTRACTION_DAILY_CAP_PER_KEY,
            poll_seconds=settings.INGEST_WORKER_POLL_SECONDS,
            heartbeat_seconds=settings.INGEST_HEARTBEAT_SECONDS,
            stale_lock_seconds=settings.INGEST_STALE_LOCK_SECONDS,
            reaper_interval_seconds=settings.INGEST_REAPER_INTERVAL_SECONDS,
            shutdown_grace_seconds=settings.INGEST_SHUTDOWN_GRACE_SECONDS,
        )
        worker.start()
    application.state.ingest_worker = worker

    mcp_server: MCPServer[object] = application.state.mcp_server
    try:
        with _sigterm_worker_stop(
            worker,
            grace_seconds=settings.INGEST_SHUTDOWN_GRACE_SECONDS,
        ):
            async with mcp_server.session_manager.run():
                yield
    finally:
        application.state.ingest_worker = None
        if worker is not None:
            worker.stop(timeout=settings.INGEST_SHUTDOWN_GRACE_SECONDS)
        close_cached_provider()
        reset_rate_limiter()


def _mount_mcp(application: FastAPI) -> None:
    """Create a fresh MCPServer, wrap /mcp with Bearer auth, and attach it to the router."""
    mcp_server = create_mcp_server()
    mcp_starlette = create_mcp_http_app(mcp_server)
    if not mcp_starlette.routes:
        raise RuntimeError("MCP Starlette app exposed no routes.")
    mcp_route = mcp_starlette.routes[0]
    if not isinstance(mcp_route, Route) or mcp_route.path != "/mcp":
        raise RuntimeError("Unexpected MCP route configuration.")
    protected_endpoint = MCPBearerAuthMiddleware(mcp_route.app)
    application.router.routes.append(
        Route("/mcp", endpoint=protected_endpoint, methods=["GET", "POST", "DELETE"])
    )
    application.state.mcp_server = mcp_server


def _query_health_db() -> tuple[str, int]:
    """Verify DB reachability, pgvector >= 0.8.0, and count pending/processing ingest jobs."""
    engine = get_engine()
    with engine.connect() as conn:
        installed = conn.execute(
            text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        ).scalar_one_or_none()
        if installed is None:
            raise RuntimeError("pgvector extension 'vector' is not installed.")
        installed_version = str(installed)
        if parse_pgvector_version(installed_version)[:3] < MIN_PGVECTOR_VERSION:
            raise RuntimeError(
                f"pgvector version {installed_version} is older than required 0.8.0."
            )
        pending_count = int(
            conn.execute(
                text(
                    "SELECT COUNT(*) FROM raw_inputs "
                    "WHERE status IN ('pending', 'pending_extraction', 'processing')"
                )
            ).scalar_one()
        )
    return installed_version, pending_count


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    settings = get_settings()
    application = FastAPI(title=settings.PRODUCT_NAME, lifespan=lifespan)
    application.state.ingest_worker = None
    register_exception_handlers(application)
    application.mount(
        "/console/static",
        StaticFiles(directory=str(CONSOLE_STATIC_DIR)),
        name="console_static",
    )
    application.mount(
        "/static",
        StaticFiles(directory=str(CONSOLE_STATIC_DIR)),
        name="static",
    )
    application.include_router(v1_router)
    application.include_router(console_router)
    _mount_mcp(application)

    # Registration order matters in Starlette: last-added runs outermost.
    application.add_middleware(
        SessionMiddleware,
        secret_key=settings.SESSION_SECRET,
        session_cookie=SESSION_COOKIE_NAME,
        max_age=SESSION_MAX_AGE_SECONDS,
        same_site="lax",
        https_only=(settings.ENV == "prod"),
    )
    application.add_middleware(RequestBodyLimitMiddleware)
    application.add_middleware(IPRateLimitMiddleware)
    application.add_middleware(RequestLoggingMiddleware)

    @application.get("/.well-known/oauth-protected-resource")
    @application.get("/.well-known/oauth-protected-resource/mcp")
    def oauth_protected_resource_probe(request: Request) -> JSONResponse:
        """Decline MCP OAuth protected-resource discovery cleanly with 404."""
        logger.debug(
            "MCP OAuth discovery probe declined; static Bearer auth required path=%s",
            request.url.path,
        )
        return JSONResponse(
            status_code=404,
            content={
                "error": {
                    "code": "oauth_not_supported",
                    "message": "Static Bearer API key required; OAuth discovery is not enabled.",
                }
            },
        )

    @application.get("/healthz")
    def healthz() -> JSONResponse:
        """Return DB, pgvector, worker heartbeat, pending jobs, and provider health."""
        providers = get_provider_health_names(get_settings())
        worker_obj = cast(
            BackgroundIngestWorker | None,
            getattr(application.state, "ingest_worker", None),
        )
        worker_heartbeat_age = (
            worker_obj.last_heartbeat_age_seconds() if worker_obj is not None else None
        )
        try:
            installed_version, pending_count = _query_health_db()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Health check DB check failed error=%s", type(exc).__name__)
            return JSONResponse(
                status_code=503,
                content={
                    "status": "error",
                    "db": "unreachable",
                    "db_reachable": False,
                    "pgvector_version": None,
                    "llm": providers["llm"],
                    "embeddings": providers["embeddings"],
                    "worker_last_heartbeat_age_seconds": worker_heartbeat_age,
                    "pending_jobs": None,
                },
            )

        return JSONResponse(
            status_code=200,
            content={
                "status": "ok",
                "db": "ok",
                "db_reachable": True,
                "pgvector_version": installed_version,
                "llm": providers["llm"],
                "embeddings": providers["embeddings"],
                "worker_last_heartbeat_age_seconds": worker_heartbeat_age,
                "pending_jobs": pending_count,
            },
        )

    return application


app = create_app()
