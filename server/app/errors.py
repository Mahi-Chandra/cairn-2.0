"""Domain exceptions and FastAPI JSON error-envelope handlers."""

import logging
from collections.abc import Mapping
from contextvars import ContextVar

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import get_settings
from app.providers.base import ExtractionFailedError, LLMUnavailableError, ProviderError

logger = logging.getLogger(__name__)
_last_unhandled_request_path: ContextVar[str | None] = ContextVar(
    "_last_unhandled_request_path", default=None
)

_HTTP_ERROR_CODES: dict[int, str] = {
    400: "invalid_request",
    401: "unauthorized",
    403: "forbidden_by_trust",
    404: "not_found",
    413: "too_large",
    429: "rate_limited",
}


class CairnError(Exception):
    """Base domain exception mapped to the standard JSON error envelope."""

    status_code: int = 500
    code: str = "internal_error"
    message: str

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
    ) -> None:
        if status_code is not None:
            self.status_code = status_code
        if code is not None:
            self.code = code
        self.message = message
        super().__init__(message)


class InvalidRequestError(CairnError):
    """Raised when caller input violates request or schema rules."""

    status_code: int = 400
    code: str = "invalid_request"

    def __init__(self, message: str = "Invalid request.") -> None:
        super().__init__(message)


class UnauthorizedError(CairnError):
    """Raised when authentication credentials are missing, malformed, or invalid."""

    status_code: int = 401
    code: str = "unauthorized"

    def __init__(self, message: str = "Unauthorized.") -> None:
        super().__init__(message)


class ForbiddenByTrustError(CairnError):
    """Raised when an operation is disallowed by the caller's trust ceiling."""

    status_code: int = 403
    code: str = "forbidden_by_trust"

    def __init__(self, message: str = "Forbidden by trust policy.") -> None:
        super().__init__(message)


class NotFoundError(CairnError):
    """Raised when a requested resource does not exist for the authenticated user."""

    status_code: int = 404
    code: str = "not_found"

    def __init__(self, message: str = "Not found.") -> None:
        super().__init__(message)


class TooLargeError(CairnError):
    """Raised when a request payload exceeds allowed size limits."""

    status_code: int = 413
    code: str = "too_large"

    def __init__(self, message: str = "Payload too large.") -> None:
        super().__init__(message)


class RateLimitedError(CairnError):
    """Raised when an API key exceeds its per-minute request limit."""

    status_code: int = 429
    code: str = "rate_limited"

    def __init__(self, message: str = "Rate limit exceeded.") -> None:
        super().__init__(message)


class QuotaExceededError(CairnError):
    """Raised when an API key reaches its maximum allowed quarantined facts."""

    status_code: int = 429
    code: str = "quota_exceeded"

    def __init__(
        self, message: str = "Quarantined memory quota exceeded for this API key."
    ) -> None:
        super().__init__(message)


def error_response(
    status_code: int,
    code: str,
    message: str,
    *,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """Build a JSONResponse matching the standard Cairn error envelope."""
    merged_headers: dict[str, str] = dict(headers) if headers is not None else {}
    lower_keys = {k.lower() for k in merged_headers}
    if status_code == 401 and "www-authenticate" not in lower_keys:
        merged_headers["WWW-Authenticate"] = "Bearer"
    if status_code == 429 and "retry-after" not in lower_keys:
        merged_headers["Retry-After"] = "60"
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
        headers=merged_headers or None,
    )


class _BodyTooLargeError(Exception):
    """Internal sentinel raised when streamed request bytes exceed the byte cap."""


class RequestBodyLimitMiddleware:
    """ASGI middleware enforcing a hard HTTP request body byte cap across REST and /mcp."""

    def __init__(self, app: ASGIApp, max_body_bytes: int | None = None) -> None:
        """Store wrapped ASGI app and optional override byte limit."""
        self.app = app
        self._max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Reject requests whose Content-Length or streamed body exceeds MAX_REQUEST_BODY_BYTES."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        max_bytes = (
            self._max_body_bytes
            if self._max_body_bytes is not None
            else get_settings().MAX_REQUEST_BODY_BYTES
        )

        for raw_name, raw_value in scope.get("headers", ()):
            if raw_name.lower() == b"content-length":
                try:
                    declared_length = int(raw_value.decode("ascii").strip())
                except ValueError:
                    break
                if declared_length > max_bytes:
                    response = error_response(
                        413,
                        "too_large",
                        "Request body exceeds maximum allowed size.",
                    )
                    await response(scope, receive, send)
                    return
                break

        bytes_seen = 0
        too_large = False
        response_started = False

        async def limited_receive() -> Message:
            nonlocal bytes_seen, too_large
            message = await receive()
            if message.get("type") == "http.request":
                chunk = message.get("body", b"")
                if isinstance(chunk, bytes | bytearray):
                    bytes_seen += len(chunk)
                if bytes_seen > max_bytes:
                    too_large = True
                    raise _BodyTooLargeError()
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal response_started
            if too_large:
                return
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _BodyTooLargeError:
            pass
        if too_large and not response_started:
            response = error_response(
                413,
                "too_large",
                "Request body exceeds maximum allowed size.",
            )
            await response(scope, receive, send)


def _format_validation_error(exc: RequestValidationError) -> str:
    """Summarize validation errors using field locations and messages without raw input."""
    parts: list[str] = []
    for err in exc.errors():
        if not isinstance(err, dict):
            continue
        raw_loc = err.get("loc", ())
        if isinstance(raw_loc, list | tuple):
            loc = ".".join(str(item) for item in raw_loc)
        else:
            loc = str(raw_loc)
        msg = str(err.get("msg", "Invalid value"))
        parts.append(f"{loc}: {msg}" if loc else msg)
        if len(parts) >= 5:
            break
    return "; ".join(parts) if parts else "Invalid request."


def _handle_cairn_error(_request: Request, exc: Exception) -> JSONResponse:
    """Handle CairnError subclasses with their configured status code and error code."""
    if not isinstance(exc, CairnError):
        return error_response(500, "internal_error", "Internal server error.")
    return error_response(exc.status_code, exc.code, exc.message)


def _handle_provider_error(_request: Request, exc: Exception) -> JSONResponse:
    """Map LLM provider failures to 502/503 JSON error responses without leaking internals."""
    if isinstance(exc, LLMUnavailableError):
        return error_response(503, exc.code, exc.message)
    if isinstance(exc, ExtractionFailedError):
        return error_response(502, exc.code, exc.message)
    if isinstance(exc, ProviderError):
        return error_response(502, exc.code, exc.message)
    return error_response(502, "provider_error", "Provider error.")


def _handle_validation_error(_request: Request, exc: Exception) -> JSONResponse:
    """Map FastAPI request validation errors to HTTP 400 invalid_request responses."""
    if not isinstance(exc, RequestValidationError):
        return error_response(400, "invalid_request", "Invalid request.")
    return error_response(400, "invalid_request", _format_validation_error(exc))


def _handle_http_exception(_request: Request, exc: Exception) -> JSONResponse:
    """Map Starlette HTTPException instances to the standard JSON error envelope."""
    if not isinstance(exc, StarletteHTTPException):
        return error_response(500, "http_error", "HTTP error.")
    code = _HTTP_ERROR_CODES.get(exc.status_code, "http_error")
    message = exc.detail if isinstance(exc.detail, str) and exc.detail else "Request failed."
    return error_response(exc.status_code, code, message)


def _handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
    """Log only exception class and path, then return a fixed 500 internal_error envelope."""
    path = request.url.path
    _last_unhandled_request_path.set(path)
    logger.error("Unhandled exception %s on path=%s", type(exc).__name__, path)
    return error_response(500, "internal_error", "Internal server error.")


class SanitizedUvicornErrorFilter(logging.Filter):
    """Strip exception messages and tracebacks from uvicorn.error logs (T10)."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Replace exception details on uvicorn.error records with class name and path only."""
        if record.exc_info is not None:
            exc_type, exc_val, _tb = record.exc_info
            if exc_type is not None:
                exc_name = exc_type.__name__
            elif exc_val is not None:
                exc_name = type(exc_val).__name__
            else:
                exc_name = "Exception"
            path = getattr(record, "request_path", None) or _last_unhandled_request_path.get()
            record.exc_info = None
            record.exc_text = None
            record.msg = "Unhandled exception %s on path=%s"
            record.args = (exc_name, path or "unknown")
        return True


def install_uvicorn_error_filter() -> None:
    """Attach SanitizedUvicornErrorFilter to uvicorn.error once."""
    uv_logger = logging.getLogger("uvicorn.error")
    if not any(isinstance(f, SanitizedUvicornErrorFilter) for f in uv_logger.filters):
        uv_logger.addFilter(SanitizedUvicornErrorFilter())


def register_exception_handlers(app: FastAPI) -> None:
    """Register Cairn domain, provider, validation, HTTP, and catch-all exception handlers."""
    install_uvicorn_error_filter()
    app.add_exception_handler(CairnError, _handle_cairn_error)
    app.add_exception_handler(ProviderError, _handle_provider_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    app.add_exception_handler(Exception, _handle_unexpected_exception)
