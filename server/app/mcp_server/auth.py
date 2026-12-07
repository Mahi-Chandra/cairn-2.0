"""Bearer API key authentication middleware and per-call session helpers for MCP."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager

import anyio
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.auth.keys import UNIFORM_UNAUTHORIZED_MESSAGE, Principal, authenticate_api_key
from app.auth.rate_limit import check_key_rate_limit
from app.db import get_session_factory
from app.errors import RateLimitedError, UnauthorizedError, error_response


def resolve_authorization_header(headers: Mapping[str, str] | None) -> str | None:
    """Return the Authorization header value using case-insensitive lookup, or None."""
    if headers is None:
        return None
    for key, value in headers.items():
        if key.lower() == "authorization":
            return value
    return None


@contextmanager
def mcp_tool_session(headers: Mapping[str, str] | None) -> Iterator[tuple[Session, Principal]]:
    """Open a fresh sync DB session, authenticate Bearer headers, and release auth tx before work."""
    db = get_session_factory()()
    try:
        principal = authenticate_api_key(db, resolve_authorization_header(headers))
        # End the read-only auth transaction so no DB connection stays checked out during LLM/embed calls.
        if db.in_transaction():
            db.rollback()
        yield db, principal
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def authenticate_mcp_headers(headers: Mapping[str, str] | None) -> Principal:
    """Authenticate an MCP HTTP request's headers and enforce DB-backed key rate limit."""
    with mcp_tool_session(headers) as (db, principal):
        check_key_rate_limit(principal.key_id, db=db)
        return principal


def _asgi_headers_to_dict(scope: Scope) -> dict[str, str]:
    """Decode raw ASGI header pairs into a lowercase-keyed dictionary."""
    headers: dict[str, str] = {}
    for raw_name, raw_value in scope.get("headers", ()):
        name = raw_name.decode("latin-1").lower()
        value = raw_value.decode("latin-1")
        if name in headers:
            headers[name] = f"{headers[name]}, {value}"
        else:
            headers[name] = value
    return headers


class MCPBearerAuthMiddleware:
    """ASGI middleware enforcing Bearer API key auth before requests reach MCP."""

    def __init__(self, app: ASGIApp) -> None:
        """Store the wrapped ASGI application."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Authenticate HTTP requests via Bearer API key or return a uniform 401 JSON error."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers_dict = _asgi_headers_to_dict(scope)
        try:
            principal = await anyio.to_thread.run_sync(authenticate_mcp_headers, headers_dict)
        except UnauthorizedError:
            response = JSONResponse(
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
                content={
                    "error": {
                        "code": "unauthorized",
                        "message": UNIFORM_UNAUTHORIZED_MESSAGE,
                    }
                },
            )
            await response(scope, receive, send)
            return
        except RateLimitedError as exc:
            response = error_response(429, exc.code, exc.message)
            await response(scope, receive, send)
            return

        state = scope.get("state")
        if not isinstance(state, dict):
            state = {}
            scope["state"] = state
        state["cairn_key_id"] = str(principal.key_id)

        await self.app(scope, receive, send)
