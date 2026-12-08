"""Per-key DB-backed and per-IP sliding-window rate limiters plus ASGI middleware."""

import ipaddress
import threading
import time
import uuid
from collections import deque
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import get_settings
from app.errors import RateLimitedError, error_response
from app.models import RateLimitBucket

WINDOW_SECONDS = 60.0

type _IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
type _IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


class SlidingWindowRateLimiter:
    """Thread-safe 60-second sliding-window request limiter keyed by API key ID or client IP."""

    def __init__(self, window_seconds: float = WINDOW_SECONDS) -> None:
        """Initialize the sliding-window state and synchronization lock."""
        self._window_seconds = window_seconds
        self._lock = threading.Lock()
        self._buckets: dict[uuid.UUID | str, deque[float]] = {}

    def check_and_record(
        self,
        key_id: uuid.UUID | str,
        *,
        limit: int,
        now: float | None = None,
    ) -> None:
        """Record one request for key_id or raise RateLimitedError if limit is reached."""
        if limit <= 0:
            return

        current_time = now if now is not None else time.monotonic()
        cutoff = current_time - self._window_seconds
        with self._lock:
            bucket = self._buckets.setdefault(key_id, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                raise RateLimitedError("Rate limit exceeded.")
            bucket.append(current_time)

    def reset(self) -> None:
        """Clear all recorded request timestamps."""
        with self._lock:
            self._buckets.clear()


_rate_limiter = SlidingWindowRateLimiter()
_ip_rate_limiter = SlidingWindowRateLimiter()


def check_key_rate_limit_db(
    db: Session,
    key_id: uuid.UUID,
    *,
    limit: int,
    now_dt: datetime | None = None,
) -> None:
    """Atomically increment per-key minute bucket in Postgres and enforce limit across workers."""
    if limit <= 0:
        return
    current_dt = now_dt if now_dt is not None else datetime.now(UTC)
    window_minute = int(current_dt.timestamp() // 60)
    stmt = (
        pg_insert(RateLimitBucket)
        .values(key_id=key_id, window_minute=window_minute, count=1)
        .on_conflict_do_update(
            index_elements=["key_id", "window_minute"],
            set_={"count": RateLimitBucket.count + 1},
        )
        .returning(RateLimitBucket.count)
    )
    count = int(db.execute(stmt).scalar_one())
    if count == 1:
        db.execute(
            delete(RateLimitBucket).where(
                RateLimitBucket.key_id == key_id,
                RateLimitBucket.window_minute < window_minute - 5,
            )
        )
    db.commit()
    if count > limit:
        raise RateLimitedError("Rate limit exceeded.")


def check_key_rate_limit(
    key_id: uuid.UUID,
    *,
    limit: int | None = None,
    now: float | None = None,
    db: Session | None = None,
    now_dt: datetime | None = None,
) -> None:
    """Check and record one request against the configured per-key per-minute limit."""
    resolved_limit = limit if limit is not None else get_settings().RATE_LIMIT_REQUESTS_PER_MINUTE
    if db is not None:
        check_key_rate_limit_db(db, key_id, limit=resolved_limit, now_dt=now_dt)
        return
    _rate_limiter.check_and_record(key_id, limit=resolved_limit, now=now)


def asgi_headers_to_dict(scope: Scope) -> dict[str, str]:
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


def extract_peer_host(scope: Scope) -> str | None:
    """Return the client host string from an ASGI scope, or None if unavailable."""
    client = scope.get("client")
    if isinstance(client, tuple | list) and len(client) >= 1:
        host = client[0]
        if isinstance(host, str):
            return host
        if isinstance(host, bytes | bytearray):
            return host.decode("latin-1")
    return None


def _parse_ip_token(raw: str | None) -> _IPAddress | None:
    """Parse an IPv4/IPv6 string (stripping optional :port or [ipv6]:port), or return None."""
    if raw is None:
        return None
    candidate = raw.strip()
    if not candidate:
        return None

    if candidate.startswith("["):
        closing = candidate.find("]")
        if closing == -1:
            return None
        host_part = candidate[1:closing]
        rest = candidate[closing + 1 :]
        if rest and (not rest.startswith(":") or not rest[1:].isdigit()):
            return None
        try:
            return ipaddress.ip_address(host_part)
        except ValueError:
            return None

    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        pass

    if candidate.count(":") == 1:
        host_part, port_part = candidate.rsplit(":", 1)
        if port_part.isdigit():
            try:
                return ipaddress.ip_address(host_part)
            except ValueError:
                return None
    return None


def _parse_trusted_networks(cidrs: Sequence[str]) -> tuple[_IPNetwork, ...]:
    """Parse CIDR strings into ipaddress network objects, skipping blank or invalid entries."""
    networks: list[_IPNetwork] = []
    for raw_cidr in cidrs:
        cleaned = raw_cidr.strip()
        if not cleaned:
            continue
        try:
            networks.append(ipaddress.ip_network(cleaned, strict=False))
        except ValueError:
            continue
    return tuple(networks)


def _is_trusted_proxy(ip: _IPAddress, networks: Sequence[_IPNetwork]) -> bool:
    """Return True when ip falls inside any configured trusted proxy CIDR."""
    return any(ip in net for net in networks)


def _get_header_ci(headers: Mapping[str, str] | None, name: str) -> str | None:
    """Return the first header value matching name case-insensitively, or None."""
    if headers is None:
        return None
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def resolve_client_ip(
    headers: Mapping[str, str] | None,
    peer_host: str | None,
    *,
    trusted_proxy_cidrs: Sequence[str] | None = None,
) -> str:
    """Resolve client IP, trusting X-Forwarded-For only when peer_host is a trusted proxy."""
    cleaned_peer = peer_host.strip() if peer_host else ""
    peer_ip = _parse_ip_token(cleaned_peer)
    if peer_ip is None:
        return cleaned_peer or "unknown"

    resolved_cidrs = (
        trusted_proxy_cidrs
        if trusted_proxy_cidrs is not None
        else get_settings().TRUSTED_PROXY_CIDRS
    )
    trusted_networks = _parse_trusted_networks(resolved_cidrs)
    if not _is_trusted_proxy(peer_ip, trusted_networks):
        return str(peer_ip)

    xff = _get_header_ci(headers, "x-forwarded-for")
    if not xff:
        return str(peer_ip)

    # Walk right-to-left, stripping known trusted proxies until the first untrusted client IP.
    for part in reversed(xff.split(",")):
        hop_ip = _parse_ip_token(part)
        if hop_ip is None:
            return str(peer_ip)
        if not _is_trusted_proxy(hop_ip, trusted_networks):
            return str(hop_ip)

    return str(peer_ip)


def check_ip_rate_limit(
    client_ip: str,
    *,
    limit: int | None = None,
    now: float | None = None,
) -> None:
    """Check and record one request against the configured per-IP per-minute limit."""
    resolved_limit = limit if limit is not None else get_settings().IP_RATE_LIMIT_PER_MIN
    _ip_rate_limiter.check_and_record(client_ip, limit=resolved_limit, now=now)


def is_unauthenticated_rate_limited_path(path: str) -> bool:
    """Return True for public unauthenticated endpoints subject to per-IP rate limiting."""
    return path in ("/healthz", "/login") or path.startswith(("/auth/google/", "/.well-known/"))


class IPRateLimitMiddleware:
    """Pure ASGI middleware enforcing per-IP rate limits on public unauthenticated endpoints."""

    def __init__(self, app: ASGIApp) -> None:
        """Store the wrapped ASGI application."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Enforce per-IP rate limiting on configured public HTTP endpoints."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        raw_path = scope.get("path", "")
        path = raw_path if isinstance(raw_path, str) else ""
        if not is_unauthenticated_rate_limited_path(path):
            await self.app(scope, receive, send)
            return

        headers_dict = asgi_headers_to_dict(scope)
        client_ip = resolve_client_ip(headers_dict, extract_peer_host(scope))
        try:
            check_ip_rate_limit(client_ip)
        except RateLimitedError as exc:
            response = error_response(429, exc.code, exc.message)
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)


def reset_rate_limiter() -> None:
    """Reset module-level per-key and per-IP sliding-window rate limiters."""
    _rate_limiter.reset()
    _ip_rate_limiter.reset()
