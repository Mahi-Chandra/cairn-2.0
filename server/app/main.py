"""FastAPI application entrypoint, middleware, REST v1 routes, worker, and MCP mount."""

import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from mcp.server.mcpserver import MCPServer
from starlette.middleware.sessions import SessionMiddleware
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.v1 import router as v1_router
from app.auth.rate_limit import reset_rate_limiter
from app.auth.session import SESSION_COOKIE_NAME, SESSION_MAX_AGE_SECONDS
from app.config import get_provider_health_names, get_settings, validate_startup_settings
from app.console import CONSOLE_STATIC_DIR, console_router
from app.db import (
    get_engine,
    get_session_factory,
    verify_embedding_schema_dim,
    verify_pgvector_version,
)
from app.errors import RequestBodyLimitMiddleware, register_exception_handlers
from app.mcp_server.auth import MCPBearerAuthMiddleware
from app.mcp_server.server import create_mcp_http_app, create_mcp_server
from app.memory.worker import BackgroundIngestWorker
from app.providers.factory import close_cached_provider, get_cached_provider

logger = logging.getLogger("app.request")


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
            logger.info(
                "http_request method=%s path=%s status=%d key_id=%s duration_ms=%.2f",
                method,
                path,
                status_code if status_code is not None else 500,
                key_id if isinstance(key_id, str) and key_id else "-",
                duration_ms,
            )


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
        )
        worker.start()

    mcp_server: MCPServer[object] = application.state.mcp_server
    try:
        async with mcp_server.session_manager.run():
            yield
    finally:
        if worker is not None:
            worker.stop()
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


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    settings = get_settings()
    application = FastAPI(title=settings.PRODUCT_NAME, lifespan=lifespan)
    register_exception_handlers(application)
    application.mount(
        "/console/static",
        StaticFiles(directory=str(CONSOLE_STATIC_DIR)),
        name="console_static",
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
    application.add_middleware(RequestLoggingMiddleware)

    @application.get("/healthz")
    def healthz() -> dict[str, str]:
        """Return server health status and active provider names (no keys or prefixes)."""
        providers = get_provider_health_names(get_settings())
        return {
            "status": "ok",
            "llm": providers["llm"],
            "embeddings": providers["embeddings"],
        }

    return application


app = create_app()
