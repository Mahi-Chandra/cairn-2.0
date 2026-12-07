"""Integration and unit tests for API key generation, auth, throttling, and error envelopes."""

import hashlib
import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.auth.keys import (
    Principal,
    authenticate_api_key,
    create_api_key,
    generate_api_key,
    hash_api_key,
)
from app.config import get_settings
from app.deps import get_db, get_principal
from app.errors import (
    ForbiddenByTrustError,
    InvalidRequestError,
    NotFoundError,
    TooLargeError,
    UnauthorizedError,
)
from app.main import create_app
from app.models import ApiKey, User
from app.providers.base import ExtractionFailedError, LLMUnavailableError

UNIFORM_401_BODY = {"error": {"code": "unauthorized", "message": "Unauthorized."}}


def _create_user(db_session: Session, suffix: str | None = None) -> User:
    """Insert and flush a test User row."""
    token = suffix or uuid.uuid4().hex[:8]
    user = User(
        google_sub=f"sub-{token}",
        email=f"user-{token}@example.com",
        name="Key Test User",
    )
    db_session.add(user)
    db_session.flush()
    return user


def _build_auth_test_app(db_session: Session) -> FastAPI:
    """Create a FastAPI app wired to the test database with a protected GET test route."""
    app = create_app()
    session_factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)

    def _override_get_db() -> Iterator[Session]:
        db = session_factory()
        try:
            yield db
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db

    @app.get("/_test/whoami")
    def whoami(
        principal: Annotated[Principal, Depends(get_principal)],
    ) -> dict[str, str]:
        return {
            "user_id": str(principal.user_id),
            "key_id": str(principal.key_id),
            "key_kind": principal.key_kind,
            "max_trust": principal.max_trust,
        }

    return app


def test_generate_and_create_api_key(db_session: Session) -> None:
    """Verify KEY_PREFIX usage, SHA-256 hashing, non-secret prefix, and DB persistence."""
    settings = get_settings()
    raw_key, key_prefix, key_hash = generate_api_key()

    assert raw_key.startswith(f"{settings.KEY_PREFIX}_")
    assert len(raw_key) > len(f"{settings.KEY_PREFIX}_") + 16
    assert key_prefix == raw_key[:12]
    assert key_prefix != raw_key
    assert key_hash == hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
    assert key_hash == hash_api_key(raw_key)
    assert len(key_hash) == 64

    user = _create_user(db_session)
    created_row, persisted_raw_key = create_api_key(
        db_session,
        user_id=user.id,
        name="Assistant Key",
        kind="assistant",
        max_trust="medium",
    )
    db_session.commit()

    stored = db_session.execute(select(ApiKey).where(ApiKey.id == created_row.id)).scalar_one()

    assert stored.user_id == user.id
    assert stored.name == "Assistant Key"
    assert stored.kind == "assistant"
    assert stored.max_trust == "medium"
    assert stored.key_prefix == persisted_raw_key[:12]
    assert stored.key_hash == hashlib.sha256(persisted_raw_key.encode("utf-8")).hexdigest()
    assert persisted_raw_key not in {
        stored.name,
        stored.kind,
        stored.max_trust,
        stored.key_prefix,
        stored.key_hash,
    }


def test_authenticate_api_key_valid_and_last_used_throttle(db_session: Session) -> None:
    """Verify Principal fields, 60s last_used_at throttling, and read-only GET commit."""
    user = _create_user(db_session)
    key_row, raw_key = create_api_key(
        db_session,
        user_id=user.id,
        name="Primary Key",
        kind="assistant",
        max_trust="medium",
    )
    http_key_row, http_raw_key = create_api_key(
        db_session,
        user_id=user.id,
        name="HTTP Read Route Key",
        kind="app",
        max_trust="high",
    )
    db_session.commit()
    assert key_row.last_used_at is None
    assert http_key_row.last_used_at is None

    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    principal = authenticate_api_key(db_session, f"Bearer {raw_key}", now=t0)
    assert principal == Principal(
        user_id=user.id,
        key_id=key_row.id,
        key_kind="assistant",
        max_trust="medium",
    )

    db_session.refresh(key_row)
    assert key_row.last_used_at == t0

    # 30 seconds later: throttled, last_used_at stays unchanged.
    t_30s = t0 + timedelta(seconds=30)
    principal_30s = authenticate_api_key(db_session, f"Bearer {raw_key}", now=t_30s)
    assert principal_30s == principal
    db_session.refresh(key_row)
    assert key_row.last_used_at == t0

    # 61 seconds later: outside throttle window, last_used_at updates.
    t_61s = t0 + timedelta(seconds=61)
    principal_61s = authenticate_api_key(db_session, f"Bearer {raw_key}", now=t_61s)
    assert principal_61s == principal
    db_session.refresh(key_row)
    assert key_row.last_used_at == t_61s

    # Read-only HTTP GET route using Depends(get_principal) must commit last_used_at.
    app = _build_auth_test_app(db_session)
    with TestClient(app) as client:
        resp1 = client.get(
            "/_test/whoami",
            headers={"Authorization": f"Bearer {http_raw_key}"},
        )
        assert resp1.status_code == 200
        assert resp1.json() == {
            "user_id": str(user.id),
            "key_id": str(http_key_row.id),
            "key_kind": "app",
            "max_trust": "high",
        }

        db_session.expire_all()
        persisted_after_first = db_session.get(ApiKey, http_key_row.id)
        assert persisted_after_first is not None
        first_seen_at = persisted_after_first.last_used_at
        assert first_seen_at is not None

        resp2 = client.get(
            "/_test/whoami",
            headers={"Authorization": f"Bearer {http_raw_key}"},
        )
        assert resp2.status_code == 200

        db_session.expire_all()
        persisted_after_second = db_session.get(ApiKey, http_key_row.id)
        assert persisted_after_second is not None
        assert persisted_after_second.last_used_at == first_seen_at


def test_invalid_unknown_malformed_revoked_keys_uniform_401(db_session: Session) -> None:
    """Missing, non-Bearer, malformed, unknown, and revoked keys all yield identical 401 JSON."""
    user = _create_user(db_session)
    revoked_row, revoked_raw_key = create_api_key(
        db_session,
        user_id=user.id,
        name="Revoked Key",
        kind="assistant",
        max_trust="high",
    )
    revoked_row.revoked_at = datetime.now(UTC)
    db_session.commit()

    app = _build_auth_test_app(db_session)
    invalid_headers: list[dict[str, str]] = [
        {},
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer a b"},
        {"Authorization": "Bearer wrongprefix_123"},
        {"Authorization": "Bearer ck_doesnotexist123"},
        {"Authorization": f"Bearer {revoked_raw_key}"},
    ]

    with TestClient(app) as client:
        for headers in invalid_headers:
            response = client.get("/_test/whoami", headers=headers)
            assert response.status_code == 401
            assert response.json() == UNIFORM_401_BODY


class _ValidationPayload(BaseModel):
    """Test payload schema used to verify RequestValidationError conversion."""

    limit: int
    secret_value: str


@pytest.mark.parametrize(
    ("exc", "expected_status", "expected_code", "expected_message"),
    [
        (InvalidRequestError("Bad payload."), 400, "invalid_request", "Bad payload."),
        (UnauthorizedError(), 401, "unauthorized", "Unauthorized."),
        (
            ForbiddenByTrustError("Key ceiling too low."),
            403,
            "forbidden_by_trust",
            "Key ceiling too low.",
        ),
        (NotFoundError("Memory not found."), 404, "not_found", "Memory not found."),
        (TooLargeError("Payload exceeds limit."), 413, "too_large", "Payload exceeds limit."),
        (
            ExtractionFailedError("Model returned invalid JSON."),
            502,
            "extraction_failed",
            "Model returned invalid JSON.",
        ),
        (
            LLMUnavailableError("Ollama connection refused."),
            503,
            "llm_unavailable",
            "Ollama connection refused.",
        ),
    ],
)
def test_error_envelope_and_validation_conversion(
    exc: Exception,
    expected_status: int,
    expected_code: str,
    expected_message: str,
) -> None:
    """Verify all Cairn/provider error envelopes and RequestValidationError sanitization."""
    app = create_app()

    @app.get("/_test/raise")
    def raise_error() -> dict[str, str]:
        raise exc

    @app.post("/_test/validate")
    def validate_body(payload: _ValidationPayload) -> dict[str, int]:
        return {"limit": payload.limit}

    with TestClient(app) as client:
        err_resp = client.get("/_test/raise")
        assert err_resp.status_code == expected_status
        assert err_resp.json() == {"error": {"code": expected_code, "message": expected_message}}

        sensitive_bad_int = "SENSITIVE_INPUT_VALUE_DO_NOT_ECHO"
        sensitive_secret = "ck_super_secret_payload_token"
        val_resp = client.post(
            "/_test/validate",
            json={"limit": sensitive_bad_int, "secret_value": sensitive_secret},
        )
        assert val_resp.status_code == 400
        body = val_resp.json()
        assert set(body.keys()) == {"error"}
        assert body["error"]["code"] == "invalid_request"
        assert isinstance(body["error"]["message"], str)
        assert "body.limit" in body["error"]["message"]
        assert sensitive_bad_int not in val_resp.text
        assert sensitive_secret not in val_resp.text


def test_key_auth_never_logs_secrets_or_authorization_header_t10(
    db_session: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Rule T10: Logs must never contain raw API keys, key hashes, or Authorization headers."""
    user = _create_user(db_session)
    key_row, raw_key = create_api_key(
        db_session,
        user_id=user.id,
        name="Logging Check Key",
        kind="assistant",
        max_trust="high",
    )
    db_session.commit()

    valid_auth_header = f"Bearer {raw_key}"
    invalid_bearer_secret = "ck_invalid_secret_token_987654"
    invalid_bearer_header = f"Bearer {invalid_bearer_secret}"
    invalid_basic_secret = "Basic dXNlcjpzZWNyZXRwYXNzd29yZA=="

    app = _build_auth_test_app(db_session)

    with caplog.at_level(logging.DEBUG):
        principal = authenticate_api_key(db_session, valid_auth_header)
        assert principal.key_id == key_row.id

        with TestClient(app) as client:
            ok_resp = client.get("/_test/whoami", headers={"Authorization": valid_auth_header})
            assert ok_resp.status_code == 200

            bad_resp_1 = client.get(
                "/_test/whoami", headers={"Authorization": invalid_bearer_header}
            )
            assert bad_resp_1.status_code == 401

            bad_resp_2 = client.get(
                "/_test/whoami", headers={"Authorization": invalid_basic_secret}
            )
            assert bad_resp_2.status_code == 401

    combined_logs = "\n".join([caplog.text, *(record.getMessage() for record in caplog.records)])
    forbidden_values = (
        raw_key,
        key_row.key_hash,
        valid_auth_header,
        invalid_bearer_secret,
        invalid_bearer_header,
        invalid_basic_secret,
    )
    for secret in forbidden_values:
        assert secret not in combined_logs


def test_unexpected_exception_returns_fixed_500_and_sanitizes_uvicorn_logs_t10(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Rule T10: Unhandled exceptions return fixed 500 envelope and never log exception text."""
    sentinel = "SENTINEL_UNHANDLED_FACT_TEXT_T10_abc123"
    app = create_app()

    @app.get("/_test/crash")
    def crash_route() -> dict[str, str]:
        raise RuntimeError(f"Secret context: {sentinel}")

    with caplog.at_level(logging.DEBUG):
        with TestClient(app, raise_server_exceptions=False) as client:
            resp = client.get("/_test/crash")

        assert resp.status_code == 500
        assert resp.json() == {
            "error": {"code": "internal_error", "message": "Internal server error."}
        }
        assert sentinel not in resp.text

        # Simulate uvicorn.protocols.http.h11_impl logging the re-raised exception.
        try:
            raise RuntimeError(f"Secret context: {sentinel}")
        except RuntimeError as exc:
            logging.getLogger("uvicorn.error").error(
                "Exception in ASGI application\n",
                exc_info=(type(exc), exc, exc.__traceback__),
            )

    combined_logs = "\n".join([caplog.text, *(record.getMessage() for record in caplog.records)])
    assert sentinel not in combined_logs
    assert "RuntimeError" in combined_logs
    assert "/_test/crash" in combined_logs
