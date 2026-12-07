"""API key generation, hashing, bearer extraction, and authentication."""

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import CursorResult, or_, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.errors import UnauthorizedError
from app.memory.policy import KeyKind, TrustLevel
from app.models import ApiKey

UNIFORM_UNAUTHORIZED_MESSAGE = "Unauthorized."


@dataclass(frozen=True)
class Principal:
    """Authenticated API key principal scoped to a single user and trust ceiling."""

    user_id: uuid.UUID
    key_id: uuid.UUID
    key_kind: KeyKind
    max_trust: TrustLevel


def hash_api_key(raw_key: str) -> str:
    """Return the deterministic SHA-256 hex digest for a raw API key."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_api_key(prefix: str | None = None) -> tuple[str, str, str]:
    """Generate a new raw API key along with its display prefix and SHA-256 hash."""
    resolved_prefix = prefix if prefix is not None else get_settings().KEY_PREFIX
    raw_key = f"{resolved_prefix}_{secrets.token_urlsafe(32)}"
    key_prefix = raw_key[: min(12, len(raw_key))]
    key_hash = hash_api_key(raw_key)
    return raw_key, key_prefix, key_hash


def create_api_key(
    db: Session,
    *,
    user_id: uuid.UUID,
    name: str,
    kind: KeyKind,
    max_trust: TrustLevel,
    prefix: str | None = None,
) -> tuple[ApiKey, str]:
    """Insert a new API key row for a user, flush the session, and return (row, raw_key)."""
    raw_key, key_prefix, key_hash = generate_api_key(prefix=prefix)
    row = ApiKey(
        user_id=user_id,
        name=name,
        kind=kind,
        max_trust=max_trust,
        key_prefix=key_prefix,
        key_hash=key_hash,
    )
    db.add(row)
    db.flush()
    return row, raw_key


def extract_bearer_token(
    authorization: str | None,
    *,
    expected_prefix: str | None = None,
) -> str:
    """Validate an Authorization header and return the bearer token or raise UnauthorizedError."""
    if not authorization:
        raise UnauthorizedError(UNIFORM_UNAUTHORIZED_MESSAGE)

    parts = authorization.strip().split()
    if len(parts) != 2:
        raise UnauthorizedError(UNIFORM_UNAUTHORIZED_MESSAGE)

    scheme, token = parts
    resolved_prefix = expected_prefix if expected_prefix is not None else get_settings().KEY_PREFIX
    required_prefix = f"{resolved_prefix}_"
    if (
        scheme.lower() != "bearer"
        or not token
        or not token.startswith(required_prefix)
        or len(token) <= len(required_prefix)
    ):
        raise UnauthorizedError(UNIFORM_UNAUTHORIZED_MESSAGE)

    return token


def authenticate_api_key(
    db: Session,
    authorization: str | None,
    *,
    expected_prefix: str | None = None,
    now: datetime | None = None,
) -> Principal:
    """Authenticate a bearer API key, throttle last_used_at updates, and return its Principal."""
    raw_key = extract_bearer_token(authorization, expected_prefix=expected_prefix)
    key_hash = hash_api_key(raw_key)

    row = db.execute(select(ApiKey).where(ApiKey.key_hash == key_hash)).scalar_one_or_none()
    if row is None or row.revoked_at is not None:
        raise UnauthorizedError(UNIFORM_UNAUTHORIZED_MESSAGE)

    principal = Principal(
        user_id=row.user_id,
        key_id=row.id,
        key_kind=cast(KeyKind, row.kind),
        max_trust=cast(TrustLevel, row.max_trust),
    )

    current_time = now if now is not None else datetime.now(UTC)
    cutoff = current_time - timedelta(seconds=60)
    result = db.execute(
        update(ApiKey)
        .where(
            ApiKey.id == row.id,
            ApiKey.revoked_at.is_(None),
            or_(ApiKey.last_used_at.is_(None), ApiKey.last_used_at <= cutoff),
        )
        .values(last_used_at=current_time)
    )
    if isinstance(result, CursorResult) and result.rowcount > 0:
        db.commit()

    return principal
