"""Edge hardening tests: HEAD /, /healthz diagnostics, OAuth 404 logs, IP rate limits, and 413."""

import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import anyio
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import sessionmaker

from app.auth.keys import create_api_key
from app.auth.rate_limit import reset_rate_limiter, resolve_client_ip
from app.config import get_settings
from app.db import get_engine, get_session_factory
from app.main import create_app
from app.memory.policy import KeyKind, TrustLevel
from app.memory.worker import BackgroundIngestWorker
from app.models import RawInput, User
from app.providers.factory import close_cached_provider
from tests.conftest import TEST_DATABASE_URL, truncate_all_tables


@contextmanager
def _edge_app(
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    **env_overrides: str,
) -> Iterator[tuple[FastAPI, TestClient]]:
    """Build an isolated FastAPI app + TestClient against cairn_test with clean caches."""
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-at-least-32-chars-long")
    monkeypatch.setenv("ENABLE_INGEST_WORKER", "false")
    for key, value in env_overrides.items():
        monkeypatch.setenv(key, value)

    get_settings.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    close_cached_provider()
    reset_rate_limiter()
    truncate_all_tables(db_engine)
    application = create_app()
    try:
        with TestClient(application) as client:
            assert get_engine().url.database == db_engine.url.database
            yield application, client
    finally:
        reset_rate_limiter()
        close_cached_provider()
        get_session_factory.cache_clear()
        get_engine.cache_clear()
        get_settings.cache_clear()
        truncate_all_tables(db_engine)


def _create_user_and_key(
    db_engine: Engine,
    *,
    suffix: str,
    kind: KeyKind = "assistant",
    max_trust: TrustLevel = "high",
) -> tuple[uuid.UUID, str]:
    """Create a User and ApiKey directly in cairn_test and return (user_id, raw_key)."""
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    with session_factory() as db:
        user = User(
            google_sub=f"edge-sub-{suffix}",
            email=f"{suffix}@example.com",
            name=f"Edge User {suffix}",
        )
        db.add(user)
        db.flush()
        _key_row, raw_key = create_api_key(
            db,
            user_id=user.id,
            name=f"edge-key-{suffix}",
            kind=kind,
            max_trust=max_trust,
        )
        db.commit()
        return user.id, raw_key


def test_head_root_returns_200_empty_body(
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HEAD / returns 200 with an empty body and strict landing CSP header."""
    with _edge_app(db_engine, monkeypatch) as (_app, client):
        resp = client.head("/")
        assert resp.status_code == 200
        assert resp.content == b""
        csp = resp.headers.get("content-security-policy", "")
        assert "default-src 'none'" in csp
        assert "frame-ancestors 'none'" in csp


def test_healthz_reports_db_pgvector_worker_heartbeat_and_pending_jobs(
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /healthz reports DB, pgvector, worker heartbeat, pending jobs, and 503 on DB error."""
    truncate_all_tables(db_engine)
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    with session_factory() as db:
        user = User(
            google_sub="edge-healthz-sub",
            email="healthz@example.com",
            name="Healthz User",
        )
        db.add(user)
        db.flush()
        db.add(
            RawInput(
                user_id=user.id,
                container_tag="default",
                content="Pending job for healthz count.",
                declared_source="user_message",
                status="pending",
                next_attempt_at=datetime.now(UTC) + timedelta(minutes=10),
            )
        )
        db.commit()

    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-at-least-32-chars-long")
    monkeypatch.setenv("ENABLE_INGEST_WORKER", "true")
    monkeypatch.setenv("INGEST_WORKER_POLL_SECONDS", "0.05")
    get_settings.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    close_cached_provider()
    reset_rate_limiter()

    application = create_app()
    try:
        with TestClient(application) as client:
            worker = cast(BackgroundIngestWorker | None, application.state.ingest_worker)
            assert worker is not None
            assert worker.last_heartbeat_age_seconds() is not None

            ok_resp = client.get("/healthz")
            assert ok_resp.status_code == 200
            ok_body = ok_resp.json()
            assert ok_body["status"] == "ok"
            assert ok_body["db"] == "ok"
            assert ok_body["db_reachable"] is True
            assert isinstance(ok_body["pgvector_version"], str) and ok_body["pgvector_version"]
            assert ok_body["llm"] == "fake"
            assert ok_body["embeddings"] == "fake"
            assert isinstance(ok_body["worker_last_heartbeat_age_seconds"], float)
            assert ok_body["worker_last_heartbeat_age_seconds"] >= 0.0
            assert isinstance(ok_body["pending_jobs"], int) and ok_body["pending_jobs"] >= 1

            def _boom() -> tuple[str, int]:
                raise RuntimeError("boom")

            monkeypatch.setattr("app.main._query_health_db", _boom)
            err_resp = client.get("/healthz")
            assert err_resp.status_code == 503
            err_body = err_resp.json()
            assert err_body["status"] == "error"
            assert err_body["db"] == "unreachable"
            assert err_body["db_reachable"] is False
            assert err_body["pgvector_version"] is None
            assert err_body["pending_jobs"] is None
            assert isinstance(err_body["worker_last_heartbeat_age_seconds"], float)
            assert "boom" not in err_resp.text
    finally:
        reset_rate_limiter()
        close_cached_provider()
        get_session_factory.cache_clear()
        get_engine.cache_clear()
        get_settings.cache_clear()
        truncate_all_tables(db_engine)


def test_oauth_protected_resource_probes_return_deliberate_404_at_debug_level(
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """OAuth protected-resource probes return 404 oauth_not_supported and log at DEBUG only."""
    with _edge_app(db_engine, monkeypatch) as (_app, client):
        caplog.set_level(logging.DEBUG, logger="app.request")
        caplog.clear()

        paths = (
            "/.well-known/oauth-protected-resource",
            "/.well-known/oauth-protected-resource/mcp",
        )
        for path in paths:
            resp = client.get(path)
            assert resp.status_code == 404
            assert resp.json()["error"]["code"] == "oauth_not_supported"

        request_records = [r for r in caplog.records if r.name == "app.request"]
        info_records = [r for r in request_records if r.levelno == logging.INFO]
        debug_http_records = [
            r
            for r in request_records
            if r.levelno == logging.DEBUG and "http_request" in r.getMessage()
        ]
        assert info_records == []
        assert len(debug_http_records) == 2


def test_ip_rate_limit_30_per_min_on_unauthenticated_routes_and_mcp_preflight(
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """30/min per-IP cap guards public routes and bad /mcp auth; valid /mcp uses key bucket."""
    with _edge_app(
        db_engine,
        monkeypatch,
        RATE_LIMIT_REQUESTS_PER_MINUTE="35",
    ) as (_app, client):
        assert get_settings().IP_RATE_LIMIT_PER_MIN == 30

        # 1) 30 requests to /healthz succeed; 31st returns 429 with Retry-After: 60.
        for _ in range(30):
            resp = client.get("/healthz")
            assert resp.status_code == 200
        blocked_health = client.get("/healthz")
        assert blocked_health.status_code == 429
        assert blocked_health.headers.get("retry-after") == "60"
        assert blocked_health.json()["error"]["code"] == "rate_limited"

        # 2) Reset limiter: 30 split across /login, OAuth probe, and unauthenticated POST /mcp.
        reset_rate_limiter()
        for _ in range(10):
            login_resp = client.get("/login")
            assert login_resp.status_code == 200
        for _ in range(10):
            probe_resp = client.get("/.well-known/oauth-protected-resource")
            assert probe_resp.status_code == 404
        for _ in range(10):
            unauth_mcp = client.post(
                "/mcp",
                headers={"Accept": "application/json, text/event-stream"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            )
            assert unauth_mcp.status_code == 401

        blocked_mcp = client.post(
            "/mcp",
            headers={"Accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        assert blocked_mcp.status_code == 429
        assert blocked_mcp.headers.get("retry-after") == "60"
        assert blocked_mcp.json()["error"]["code"] == "rate_limited"

        blocked_login = client.get("/login")
        assert blocked_login.status_code == 429
        assert blocked_login.headers.get("retry-after") == "60"
        assert blocked_login.json()["error"]["code"] == "rate_limited"

        # 3) Reset limiter: authenticated POST /mcp uses its per-key bucket (35 > 30 IP limit).
        reset_rate_limiter()
        _uid, raw_key = _create_user_and_key(db_engine, suffix="mcp-key-bucket")
        for idx in range(1, 36):
            authed_mcp = client.post(
                "/mcp",
                headers={
                    "Authorization": f"Bearer {raw_key}",
                    "Accept": "application/json, text/event-stream",
                },
                json={"jsonrpc": "2.0", "id": idx, "method": "tools/list", "params": {}},
            )
            assert authed_mcp.status_code == 200, idx


def test_ip_rate_limiter_honors_xff_only_from_trusted_proxy(
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """X-Forwarded-For is ignored from untrusted peers and honored only from trusted proxies."""
    assert (
        resolve_client_ip(
            {"x-forwarded-for": "198.51.100.1"},
            "203.0.113.9",
            trusted_proxy_cidrs=["127.0.0.1/32", "10.0.0.0/8"],
        )
        == "203.0.113.9"
    )
    assert (
        resolve_client_ip(
            {"x-forwarded-for": "198.51.100.1"},
            "testclient",
            trusted_proxy_cidrs=["127.0.0.1/32", "10.0.0.0/8"],
        )
        == "testclient"
    )
    assert (
        resolve_client_ip(
            {"x-forwarded-for": "198.51.100.1, 10.0.0.5"},
            "127.0.0.1",
            trusted_proxy_cidrs=["127.0.0.1/32", "10.0.0.0/8"],
        )
        == "198.51.100.1"
    )

    with _edge_app(db_engine, monkeypatch) as (application, client):
        # Untrusted "testclient" peer: spoofed XFF headers share the single "testclient" bucket.
        for idx in range(30):
            forwarded = "198.51.100.1" if idx % 2 == 0 else "198.51.100.2"
            resp = client.get("/healthz", headers={"X-Forwarded-For": forwarded})
            assert resp.status_code == 200
        blocked_testclient = client.get("/healthz", headers={"X-Forwarded-For": "198.51.100.3"})
        assert blocked_testclient.status_code == 429

        async def _exercise_asgi_peers() -> None:
            # Untrusted public peer IP 203.0.113.9: ignores XFF, shares one bucket.
            reset_rate_limiter()
            untrusted_transport = httpx.ASGITransport(
                app=cast(Any, application),
                client=("203.0.113.9", 50000),
            )
            async with httpx.AsyncClient(
                transport=untrusted_transport,
                base_url="http://testserver",
            ) as untrusted_client:
                for idx in range(30):
                    forwarded = "198.51.100.1" if idx % 2 == 0 else "198.51.100.2"
                    r = await untrusted_client.get(
                        "/healthz",
                        headers={"X-Forwarded-For": forwarded},
                    )
                    assert r.status_code == 200
                r_blocked = await untrusted_client.get(
                    "/healthz",
                    headers={"X-Forwarded-For": "198.51.100.3"},
                )
                assert r_blocked.status_code == 429

            # Trusted proxy peer 127.0.0.1: honors XFF and isolates 198.51.100.1 vs .2.
            reset_rate_limiter()
            trusted_transport = httpx.ASGITransport(
                app=cast(Any, application),
                client=("127.0.0.1", 50000),
            )
            async with httpx.AsyncClient(
                transport=trusted_transport,
                base_url="http://testserver",
            ) as trusted_client:
                for _ in range(30):
                    r1 = await trusted_client.get(
                        "/healthz",
                        headers={"X-Forwarded-For": "198.51.100.1, 10.0.0.5"},
                    )
                    assert r1.status_code == 200
                r1_blocked = await trusted_client.get(
                    "/healthz",
                    headers={"X-Forwarded-For": "198.51.100.1"},
                )
                assert r1_blocked.status_code == 429

                # Distinct forwarded client 198.51.100.2 retains its own full 30-request bucket.
                for _ in range(30):
                    r2 = await trusted_client.get(
                        "/healthz",
                        headers={"X-Forwarded-For": "198.51.100.2"},
                    )
                    assert r2.status_code == 200
                r2_blocked = await trusted_client.get(
                    "/healthz",
                    headers={"X-Forwarded-For": "198.51.100.2"},
                )
                assert r2_blocked.status_code == 429

        anyio.run(_exercise_asgi_peers)


def test_body_size_cap_256kb_returns_typed_413(
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Payloads > 256 KB on /v1/memories and /mcp return 413 with error.code == too_large."""
    with _edge_app(db_engine, monkeypatch) as (_app, client):
        _uid, raw_key = _create_user_and_key(db_engine, suffix="body-cap")
        oversized_pad = b"x" * (256 * 1024 + 64)

        rest_payload = b'{"content":"' + oversized_pad + b'","source":"user_message"}'
        rest_resp = client.post(
            "/v1/memories",
            headers={
                "Authorization": f"Bearer {raw_key}",
                "Content-Type": "application/json",
            },
            content=rest_payload,
        )
        assert rest_resp.status_code == 413
        rest_body = rest_resp.json()
        assert rest_body["error"]["code"] == "too_large"
        assert isinstance(rest_body["error"]["message"], str) and rest_body["error"]["message"]

        mcp_payload = (
            b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"ingest",'
            b'"arguments":{"text":"' + oversized_pad + b'"}}}'
        )
        mcp_resp = client.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {raw_key}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            content=mcp_payload,
        )
        assert mcp_resp.status_code == 413
        mcp_body = mcp_resp.json()
        assert mcp_body["error"]["code"] == "too_large"
        assert isinstance(mcp_body["error"]["message"], str) and mcp_body["error"]["message"]
