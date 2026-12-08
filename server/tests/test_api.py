"""End-to-end tests for Cairn REST API v1, 256KB body cap, rate limit, and quarantine quota."""

import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any, Self

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import QueuePool

from app.auth.keys import create_api_key
from app.auth.rate_limit import SlidingWindowRateLimiter, reset_rate_limiter
from app.config import EXPECTED_EMBED_DIM, get_settings
from app.db import get_engine, get_session_factory
from app.errors import RateLimitedError
from app.main import create_app
from app.memory.policy import KeyKind, TrustLevel
from app.memory.schemas import (
    MAX_CONTENT_CHARS,
    MAX_LIST_LIMIT,
    MAX_QUERY_CHARS,
)
from app.models import ApiKey, Memory, MemoryEvent, RawInput, User
from app.providers.base import (
    EmbedTask,
    ExtractedFact,
    ExtractionFailedError,
    JudgeVerdict,
    LLMUnavailableError,
)
from app.providers.factory import close_cached_provider
from tests.conftest import TEST_DATABASE_URL, truncate_all_tables


@pytest.fixture()
def api_client(db_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Yield a TestClient bound to cairn_test and FakeProvider with clean state."""
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-at-least-32-chars-long")

    get_settings.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    close_cached_provider()
    reset_rate_limiter()
    truncate_all_tables(db_engine)
    try:
        with TestClient(create_app()) as client:
            assert get_engine().url.database == db_engine.url.database
            yield client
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
    revoked: bool = False,
) -> tuple[uuid.UUID, uuid.UUID, str]:
    """Create a User and ApiKey directly in cairn_test and return (user_id, key_id, raw_key)."""
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    with session_factory() as db:
        user = User(
            google_sub=f"api-sub-{suffix}",
            email=f"{suffix}@example.com",
            name=f"User {suffix}",
        )
        db.add(user)
        db.flush()
        row, raw_key = create_api_key(
            db,
            user_id=user.id,
            name=f"key-{suffix}",
            kind=kind,
            max_trust=max_trust,
        )
        if revoked:
            row.revoked_at = datetime.now(UTC)
        db.commit()
        return user.id, row.id, raw_key


def _auth_headers(raw_key: str) -> dict[str, str]:
    """Return Bearer Authorization headers for a raw Cairn API key."""
    return {"Authorization": f"Bearer {raw_key}"}


def test_healthz_and_auth_401_www_authenticate_across_routes(
    api_client: TestClient,
    db_engine: Engine,
) -> None:
    """/healthz requires no auth; invalid auth on /v1/* and /mcp returns 401 + WWW-Authenticate."""
    health = api_client.get("/healthz")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert body["db_reachable"] is True
    assert isinstance(body["pgvector_version"], str) and body["pgvector_version"]
    assert body["llm"] == "fake"
    assert body["embeddings"] == "fake"
    assert body["pending_jobs"] == 0
    assert "worker_last_heartbeat_age_seconds" in body

    _uid, _kid, revoked_key = _create_user_and_key(db_engine, suffix="revoked", revoked=True)
    bad_headers: list[dict[str, str]] = [
        {},
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer wrong_prefix_token"},
        {"Authorization": "Bearer ck_unknown_nonexistent_token"},
        {"Authorization": f"Bearer {revoked_key}"},
    ]
    endpoints: list[tuple[str, str, dict[str, Any] | None]] = [
        ("POST", "/v1/memories", {"content": "User likes tea.", "source": "user_message"}),
        ("POST", "/v1/search", {"q": "tea"}),
        ("GET", "/v1/profile", None),
        ("GET", "/v1/memories", None),
        ("GET", f"/v1/memories/{uuid.uuid4()}", None),
        ("DELETE", f"/v1/memories/{uuid.uuid4()}", None),
        (
            "POST",
            "/mcp",
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        ),
    ]

    expected_body = {"error": {"code": "unauthorized", "message": "Unauthorized."}}
    for method, path, payload in endpoints:
        for hdrs in bad_headers:
            req_headers = dict(hdrs)
            if path == "/mcp":
                req_headers["Accept"] = "application/json, text/event-stream"
            resp = api_client.request(method, path, headers=req_headers, json=payload)
            assert resp.status_code == 401, (method, path, hdrs, resp.status_code)
            assert resp.json() == expected_body
            assert resp.headers.get("www-authenticate") == "Bearer"


def test_rest_lifecycle_search_profile_detail_delete_and_t9_t11(
    api_client: TestClient,
    db_engine: Engine,
) -> None:
    """Full /v1/* CRUD/search/profile/detail/delete flow enforces T4, T8, T9, T11, and S5."""
    _uid_a, _kid_a, key_a = _create_user_and_key(
        db_engine, suffix="user-a", kind="app", max_trust="high"
    )
    _uid_b, _kid_b, key_b = _create_user_and_key(
        db_engine, suffix="user-b", kind="app", max_trust="high"
    )
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    with session_factory() as db:
        user_a = db.execute(select(User).where(User.email == "user-a@example.com")).scalar_one()
        _med_row, key_a_low_ceil = create_api_key(
            db,
            user_id=user_a.id,
            name="med-key",
            kind="assistant",
            max_trust="medium",
        )
        db.commit()

    # Add high-trust stable active memory + low-trust quarantined web_page memory for User A.
    add_active = api_client.post(
        "/v1/memories",
        headers=_auth_headers(key_a),
        json={
            "content": "Alice prefers dark mode in Neovim.",
            "source": "user_message",
            "container_tag": "work",
        },
    )
    assert add_active.status_code == 201
    active_body = add_active.json()
    assert active_body["counts"]["active"] == 1
    assert active_body["memories"][0]["status"] == "active"
    assert active_body["memories"][0]["effective_trust"] == "high"
    active_id = active_body["memories"][0]["id"]

    add_quarantined = api_client.post(
        "/v1/memories",
        headers=_auth_headers(key_a),
        json={
            "content": "Alice always uses dark mode plugins from untrusted site.",
            "source": "web_page",
            "container_tag": "work",
        },
    )
    assert add_quarantined.status_code == 201
    quarantined_body = add_quarantined.json()
    assert quarantined_body["counts"]["quarantined"] == 1
    quarantined_id = quarantined_body["memories"][0]["id"]

    # Search defaults to active only (T4); include_unverified=True returns quarantined labelled unverified (T9).
    search_default = api_client.post(
        "/v1/search",
        headers=_auth_headers(key_a),
        json={"q": "dark mode", "container_tag": "work"},
    )
    assert search_default.status_code == 200
    default_ids = [item["id"] for item in search_default.json()["memories"]]
    assert active_id in default_ids
    assert quarantined_id not in default_ids
    for item in search_default.json()["memories"]:
        assert {"source", "trust", "status", "unverified", "score", "why"} <= set(item.keys())
        assert item["unverified"] is False

    search_unverified = api_client.post(
        "/v1/search",
        headers=_auth_headers(key_a),
        json={"q": "dark mode", "container_tag": "work", "include_unverified": True},
    )
    assert search_unverified.status_code == 200
    by_id = {item["id"]: item for item in search_unverified.json()["memories"]}
    assert quarantined_id in by_id
    assert by_id[quarantined_id]["status"] == "quarantined"
    assert by_id[quarantined_id]["unverified"] is True
    assert by_id[quarantined_id]["source"] == "web_page"

    # Profile returns active facts only.
    profile = api_client.get(
        "/v1/profile",
        headers=_auth_headers(key_a),
        params={"container_tag": "work"},
    )
    assert profile.status_code == 200
    static_ids = [item["id"] for item in profile.json()["static"]]
    assert active_id in static_ids
    assert quarantined_id not in static_ids

    # Detail route returns memory and chronological content-free audit events.
    detail = api_client.get(f"/v1/memories/{active_id}", headers=_auth_headers(key_a))
    assert detail.status_code == 200
    detail_json = detail.json()
    assert detail_json["memory"]["id"] == active_id
    assert len(detail_json["events"]) == 1
    assert detail_json["events"][0]["event"] == "created"
    assert "Neovim" not in str(detail_json["events"][0]["detail"])

    # Cross-user scoping: User B sees 404 (never 403) on User A's memory and empty search.
    other_search = api_client.post(
        "/v1/search",
        headers=_auth_headers(key_b),
        json={"q": "dark mode", "container_tag": "work", "include_unverified": True},
    )
    assert other_search.status_code == 200
    assert other_search.json()["memories"] == []

    other_detail = api_client.get(f"/v1/memories/{active_id}", headers=_auth_headers(key_b))
    assert other_detail.status_code == 404
    assert other_detail.json()["error"]["code"] == "not_found"

    other_delete = api_client.delete(f"/v1/memories/{active_id}", headers=_auth_headers(key_b))
    assert other_delete.status_code == 404
    assert other_delete.json()["error"]["code"] == "not_found"

    # T8: medium-trust key cannot delete high-trust memory (403 forbidden_by_trust).
    med_delete = api_client.delete(
        f"/v1/memories/{active_id}",
        headers=_auth_headers(key_a_low_ceil),
    )
    assert med_delete.status_code == 403
    assert med_delete.json()["error"]["code"] == "forbidden_by_trust"

    # Owner high-trust key deletes memory -> 204 empty body; row deleted, forgotten event kept (S5).
    ok_delete = api_client.delete(f"/v1/memories/{active_id}", headers=_auth_headers(key_a))
    assert ok_delete.status_code == 204
    assert ok_delete.content == b""

    with session_factory() as db:
        assert db.get(Memory, uuid.UUID(active_id)) is None
        events = list(
            db.execute(select(MemoryEvent).where(MemoryEvent.user_id == user_a.id)).scalars()
        )
        assert any(evt.event == "forgotten" and evt.memory_id is None for evt in events)


def test_list_memories_cursor_pagination_and_status_filtering(
    api_client: TestClient,
    db_engine: Engine,
) -> None:
    """GET /v1/memories uses deterministic (created_at, id) keyset pagination and status filter."""
    user_id, _kid, raw_key = _create_user_and_key(db_engine, suffix="pager", kind="app")
    vec = [0.0] * EXPECTED_EMBED_DIM
    vec[0] = 1.0
    shared_ts = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)

    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    active_ids: list[str] = []
    with session_factory() as db:
        # Three rows with identical created_at plus two older rows to test full keyset tie-breaking.
        for idx in range(5):
            ts = shared_ts if idx < 3 else shared_ts - timedelta(minutes=idx)
            mem = Memory(
                user_id=user_id,
                container_tag="default",
                fact=f"Listed active fact {idx}.",
                kind="stable",
                embedding=vec,
                source="user_message",
                declared_trust="high",
                effective_trust="high",
                is_instruction=False,
                status="active",
                created_at=ts,
            )
            db.add(mem)
            db.flush()
            active_ids.append(str(mem.id))

        rejected = Memory(
            user_id=user_id,
            container_tag="default",
            fact="Hidden rejected fact.",
            kind="stable",
            embedding=vec,
            source="web_page",
            declared_trust="low",
            effective_trust="low",
            is_instruction=False,
            status="rejected",
        )
        db.add(rejected)
        db.commit()

    seen: list[str] = []
    cursor: str | None = None
    for page_idx in range(3):
        params: dict[str, Any] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        resp = api_client.get("/v1/memories", headers=_auth_headers(raw_key), params=params)
        assert resp.status_code == 200
        body = resp.json()
        page_ids = [item["id"] for item in body["memories"]]
        assert all("Hidden rejected fact." not in item["fact"] for item in body["memories"])
        seen.extend(page_ids)
        cursor = body["next_cursor"]
        if page_idx < 2:
            assert len(page_ids) == 2
            assert cursor is not None
        else:
            assert len(page_ids) == 1
            assert cursor is None

    assert len(seen) == 5
    assert set(seen) == set(active_ids)

    # Rejected memories appear only when explicitly requested with status=rejected.
    rej_resp = api_client.get(
        "/v1/memories",
        headers=_auth_headers(raw_key),
        params={"status": "rejected"},
    )
    assert rej_resp.status_code == 200
    assert [item["fact"] for item in rej_resp.json()["memories"]] == ["Hidden rejected fact."]

    # Invalid cursor, status, or limit return 400 invalid_request envelope.
    for bad_params in (
        {"cursor": "not-valid-base64!"},
        {"status": "bogus"},
        {"limit": 0},
        {"limit": MAX_LIST_LIMIT + 1},
        {"container_tag": "bad/tag"},
    ):
        err_resp = api_client.get(
            "/v1/memories",
            headers=_auth_headers(raw_key),
            params=bad_params,
        )
        assert err_resp.status_code == 400
        assert err_resp.json()["error"]["code"] == "invalid_request"


def test_body_size_cap_256kb_and_oversized_content_q_413(
    api_client: TestClient,
    db_engine: Engine,
) -> None:
    """256KB cap rejects REST and /mcp via Content-Length or streaming; >20k content and >2k q -> 413."""
    _uid, _kid, raw_key = _create_user_and_key(db_engine, suffix="size-cap")

    # 1) Content-Length > 256 KB rejected on both /v1/memories and /mcp.
    oversized_bytes = b'{"content":"' + (b"x" * (256 * 1024 + 50)) + b'","source":"user_message"}'
    rest_big = api_client.post(
        "/v1/memories",
        headers={**_auth_headers(raw_key), "Content-Type": "application/json"},
        content=oversized_bytes,
    )
    assert rest_big.status_code == 413
    assert rest_big.json()["error"]["code"] == "too_large"

    mcp_big_bytes = (
        b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"ingest","arguments":{"text":"'
        + (b"y" * (256 * 1024 + 50))
        + b'"}}}'
    )
    mcp_big = api_client.post(
        "/mcp",
        headers={
            **_auth_headers(raw_key),
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
        content=mcp_big_bytes,
    )
    assert mcp_big.status_code == 413
    assert mcp_big.json()["error"]["code"] == "too_large"

    # 2) Streamed/chunked upload without Content-Length exceeding 256 KB also returns 413.
    def _chunk_stream() -> Iterator[bytes]:
        yield b'{"content":"'
        for _ in range(10):
            yield b"z" * (30 * 1024)
        yield b'","source":"user_message"}'

    chunked_rest = api_client.post(
        "/v1/memories",
        headers={**_auth_headers(raw_key), "Content-Type": "application/json"},
        content=_chunk_stream(),
    )
    assert chunked_rest.status_code == 413
    assert chunked_rest.json()["error"]["code"] == "too_large"

    # 3) Body under 256 KB passes body middleware; >20,000-char content and >2,000-char q return 413.
    oversized_content = api_client.post(
        "/v1/memories",
        headers=_auth_headers(raw_key),
        json={"content": "a" * (MAX_CONTENT_CHARS + 1), "source": "user_message"},
    )
    assert oversized_content.status_code == 413
    assert oversized_content.json()["error"]["code"] == "too_large"

    oversized_q = api_client.post(
        "/v1/search",
        headers=_auth_headers(raw_key),
        json={"q": "q" * (MAX_QUERY_CHARS + 1)},
    )
    assert oversized_q.status_code == 413
    assert oversized_q.json()["error"]["code"] == "too_large"

    # 4) FastAPI RequestValidationError converts cleanly to 400 invalid_request envelope.
    bad_schema = api_client.post(
        "/v1/memories",
        headers=_auth_headers(raw_key),
        json={"content": "   ", "source": "invalid_source"},
    )
    assert bad_schema.status_code == 400
    assert bad_schema.json()["error"]["code"] == "invalid_request"


def test_rest_auth_ends_transaction_before_provider_embed(
    api_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REST get_principal ends auth tx before provider.embed runs (pool.checkedout() == 0)."""
    _uid, key_id, raw_key = _create_user_and_key(db_engine, suffix="rest-pool")
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    with session_factory() as db:
        row = db.get(ApiKey, key_id)
        assert row is not None
        row.last_used_at = datetime.now(UTC)
        db.commit()

    checked_out_counts: list[int] = []

    class _PoolSpyProvider:
        def extract(self, text: str) -> list[ExtractedFact]:
            del text
            return [ExtractedFact(fact="User drinks matcha.", kind="stable", is_instruction=False)]

        def embed(self, texts: list[str], *, task: EmbedTask | None = None) -> list[list[float]]:
            del task
            pool = get_engine().pool
            assert isinstance(pool, QueuePool)
            checked_out_counts.append(pool.checkedout())
            vec = [0.0] * EXPECTED_EMBED_DIM
            vec[0] = 1.0
            return [vec for _ in texts]

        def judge(self, new_fact: str, existing_fact: str) -> JudgeVerdict:
            del new_fact, existing_fact
            return "unrelated"

    monkeypatch.setattr("app.deps.get_cached_provider", lambda: _PoolSpyProvider())

    add_resp = api_client.post(
        "/v1/memories",
        headers=_auth_headers(raw_key),
        json={"content": "User drinks matcha.", "source": "user_message"},
    )
    assert add_resp.status_code == 201

    search_resp = api_client.post(
        "/v1/search",
        headers=_auth_headers(raw_key),
        json={"q": "matcha"},
    )
    assert search_resp.status_code == 200
    assert checked_out_counts == [0, 0]


def test_per_key_rate_limiting_across_rest_and_mcp(
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Per-key sliding-window rate limiter isolates keys and returns 429 rate_limited."""

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            return cls(2026, 12, 7, 10, 0, 15, tzinfo=tz)

    monkeypatch.setattr("app.auth.rate_limit.datetime", _FixedDatetime)
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-at-least-32-chars-long")
    monkeypatch.setenv("RATE_LIMIT_REQUESTS_PER_MINUTE", "3")

    get_settings.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    close_cached_provider()
    reset_rate_limiter()
    truncate_all_tables(db_engine)
    try:
        with TestClient(create_app()) as client:
            _uid_a, _kid_a, key_a = _create_user_and_key(db_engine, suffix="rl-a")
            _uid_b, _kid_b, key_b = _create_user_and_key(db_engine, suffix="rl-b")

            for _ in range(3):
                ok = client.get("/v1/profile", headers=_auth_headers(key_a))
                assert ok.status_code == 200

            limited = client.get("/v1/profile", headers=_auth_headers(key_a))
            assert limited.status_code == 429
            assert limited.headers.get("retry-after") == "60"
            assert limited.json() == {
                "error": {"code": "rate_limited", "message": "Rate limit exceeded."}
            }

            # Key B has its own independent limit and /mcp shares the limiter with REST.
            for idx in range(3):
                mcp_ok = client.post(
                    "/mcp",
                    headers={
                        **_auth_headers(key_b),
                        "Accept": "application/json, text/event-stream",
                    },
                    json={"jsonrpc": "2.0", "id": idx + 1, "method": "tools/list", "params": {}},
                )
                assert mcp_ok.status_code == 200

            mcp_limited = client.post(
                "/mcp",
                headers={
                    **_auth_headers(key_b),
                    "Accept": "application/json, text/event-stream",
                },
                json={"jsonrpc": "2.0", "id": 99, "method": "tools/list", "params": {}},
            )
            assert mcp_limited.status_code == 429
            assert mcp_limited.headers.get("retry-after") == "60"
            assert mcp_limited.json()["error"]["code"] == "rate_limited"
    finally:
        reset_rate_limiter()
        close_cached_provider()
        get_session_factory.cache_clear()
        get_engine.cache_clear()
        get_settings.cache_clear()
        truncate_all_tables(db_engine)

    # Deterministic window expiry test using explicit injected timestamps (no sleeping).
    limiter = SlidingWindowRateLimiter(window_seconds=60.0)
    kid = uuid.uuid4()
    limiter.check_and_record(kid, limit=2, now=100.0)
    limiter.check_and_record(kid, limit=2, now=110.0)
    with pytest.raises(RateLimitedError):
        limiter.check_and_record(kid, limit=2, now=120.0)
    limiter.check_and_record(kid, limit=2, now=161.0)


def test_per_key_quarantine_quota_enforced_and_restored_after_delete(
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Over-quota quarantined facts are gracefully skipped & counted without failing active facts."""
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-at-least-32-chars-long")
    monkeypatch.setenv("MAX_QUARANTINED_PER_KEY", "2")

    get_settings.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    close_cached_provider()
    reset_rate_limiter()
    truncate_all_tables(db_engine)
    try:
        with TestClient(create_app()) as client:
            uid_a, _kid_a, key_a = _create_user_and_key(
                db_engine, suffix="quota-a", max_trust="high"
            )
            _uid_b, _kid_b, key_b = _create_user_and_key(
                db_engine, suffix="quota-b", max_trust="high"
            )

            first = client.post(
                "/v1/memories",
                headers=_auth_headers(key_a),
                json={"content": "Quarantined web fact one.", "source": "web_page"},
            )
            assert first.status_code == 201
            assert first.json()["counts"]["quarantine_dropped"] == 0
            first_id = first.json()["memories"][0]["id"]

            second = client.post(
                "/v1/memories",
                headers=_auth_headers(key_a),
                json={"content": "Quarantined web fact two.", "source": "web_page"},
            )
            assert second.status_code == 201
            assert second.json()["counts"]["quarantine_dropped"] == 0

            # 3rd quarantined fact skips insertion & increments quarantine_dropped (never fails add).
            third = client.post(
                "/v1/memories",
                headers=_auth_headers(key_a),
                json={"content": "Quarantined web fact three.", "source": "web_page"},
            )
            assert third.status_code == 201
            third_body = third.json()
            assert third_body["counts"]["quarantined"] == 0
            assert third_body["counts"]["quarantine_dropped"] == 1
            assert third_body["memories"] == []

            # MCP ingest queues the job; draining worker enforces quarantine quota gracefully.
            mcp_over_quota = client.post(
                "/mcp",
                headers={
                    **_auth_headers(key_a),
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 77,
                    "method": "tools/call",
                    "params": {
                        "name": "ingest",
                        "arguments": {
                            "text": "Quarantined web fact via MCP.",
                            "origin": "pasted",
                            "source": "other",
                        },
                    },
                },
            )
            assert mcp_over_quota.status_code == 200
            mcp_text = mcp_over_quota.json()["result"]["content"][0]["text"]
            assert "Accepted for background extraction" in mcp_text

            # High-trust active facts still succeed for Key A and Key B retains its own quota.
            active_ok = client.post(
                "/v1/memories",
                headers=_auth_headers(key_a),
                json={"content": "User lives in Prague.", "source": "user_message"},
            )
            assert active_ok.status_code == 201
            assert active_ok.json()["counts"]["active"] == 1
            assert active_ok.json()["counts"]["quarantine_dropped"] == 0

            key_b_ok = client.post(
                "/v1/memories",
                headers=_auth_headers(key_b),
                json={"content": "Other user web fact.", "source": "web_page"},
            )
            assert key_b_ok.status_code == 201

            # Deleting one quarantined row frees one quota slot for Key A.
            deleted = client.delete(f"/v1/memories/{first_id}", headers=_auth_headers(key_a))
            assert deleted.status_code == 204
            retry_third = client.post(
                "/v1/memories",
                headers=_auth_headers(key_a),
                json={"content": "Quarantined web fact four.", "source": "web_page"},
            )
            assert retry_third.status_code == 201
            assert retry_third.json()["counts"]["quarantined"] == 1
            assert retry_third.json()["counts"]["quarantine_dropped"] == 0

            session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
            with session_factory() as db:
                raw_count = len(
                    db.execute(select(RawInput).where(RawInput.user_id == uid_a)).scalars().all()
                )
                # Deleting first_id deleted its unreferenced raw_inputs row (6 created - 1 forgotten = 5).
                assert raw_count == 5
    finally:
        reset_rate_limiter()
        close_cached_provider()
        get_session_factory.cache_clear()
        get_engine.cache_clear()
        get_settings.cache_clear()
        truncate_all_tables(db_engine)


def test_rest_provider_errors_and_redacted_structured_request_logging_t10(
    api_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Provider errors return 502/503; request logs emit metadata only without body or token (T10)."""
    _uid, key_id, raw_key = _create_user_and_key(db_engine, suffix="req-log")

    with caplog.at_level(logging.INFO, logger="app.request"):
        ok_add = api_client.post(
            "/v1/memories",
            headers=_auth_headers(raw_key),
            json={"content": "SENSITIVE_BODY_SENTINEL fact.", "source": "user_message"},
        )
        assert ok_add.status_code == 201

        ok_list = api_client.get(
            "/v1/memories",
            headers=_auth_headers(raw_key),
            params={"container_tag": "default"},
        )
        assert ok_list.status_code == 200

    req_logs = [rec.getMessage() for rec in caplog.records if rec.name == "app.request"]
    assert len(req_logs) == 2
    assert any(
        f"method=POST path=/v1/memories status=201 key_id={key_id}" in line
        and "duration_ms=" in line
        for line in req_logs
    )
    assert any(
        f"method=GET path=/v1/memories status=200 key_id={key_id}" in line
        and "duration_ms=" in line
        for line in req_logs
    )
    assert raw_key not in caplog.text
    assert "SENSITIVE_BODY_SENTINEL" not in caplog.text
    assert "Authorization" not in caplog.text

    class _UnavailableProvider:
        def extract(self, text: str) -> list[ExtractedFact]:
            del text
            raise LLMUnavailableError("Ollama down")

        def embed(self, texts: list[str], *, task: EmbedTask | None = None) -> list[list[float]]:
            del texts, task
            return []

        def judge(self, new_fact: str, existing_fact: str) -> JudgeVerdict:
            del new_fact, existing_fact
            return "unrelated"

    monkeypatch.setattr("app.deps.get_cached_provider", lambda: _UnavailableProvider())
    resp_503 = api_client.post(
        "/v1/memories",
        headers=_auth_headers(raw_key),
        json={"content": "Another fact.", "source": "user_message"},
    )
    assert resp_503.status_code == 503
    assert resp_503.json()["error"]["code"] == "llm_unavailable"

    class _BadExtractProvider(_UnavailableProvider):
        def extract(self, text: str) -> list[ExtractedFact]:
            del text
            raise ExtractionFailedError("Malformed JSON")

    monkeypatch.setattr("app.deps.get_cached_provider", lambda: _BadExtractProvider())
    resp_502 = api_client.post(
        "/v1/memories",
        headers=_auth_headers(raw_key),
        json={"content": "Another fact.", "source": "user_message"},
    )
    assert resp_502.status_code == 502
    assert resp_502.json()["error"]["code"] == "extraction_failed"


def test_assistant_key_quarantine_restrictions_vs_app_key(
    api_client: TestClient,
    db_engine: Engine,
) -> None:
    """Assistant keys cannot read/search non-active memories (403); app keys keep access."""
    uid_a, _kid_asst, assistant_key = _create_user_and_key(
        db_engine, suffix="asst-acl", kind="assistant", max_trust="high"
    )
    uid_b, _kid_b, other_app_key = _create_user_and_key(
        db_engine, suffix="other-app-acl", kind="app", max_trust="high"
    )
    del uid_b
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    vec = [0.0] * EXPECTED_EMBED_DIM
    vec[0] = 1.0
    with session_factory() as db:
        _app_row, app_key = create_api_key(
            db,
            user_id=uid_a,
            name="app-acl-key",
            kind="app",
            max_trust="high",
        )
        mems: dict[str, uuid.UUID] = {}
        for status_val in ("active", "quarantined", "superseded", "rejected"):
            mem = Memory(
                user_id=uid_a,
                container_tag="acl",
                fact=f"ACL memory {status_val} espresso.",
                kind="stable",
                embedding=vec,
                source="user_message" if status_val == "active" else "web_page",
                declared_trust="high" if status_val == "active" else "low",
                effective_trust="high" if status_val == "active" else "low",
                is_instruction=False,
                status=status_val,
            )
            db.add(mem)
            db.flush()
            mems[status_val] = mem.id
        db.commit()

    # Assistant POST /v1/search forces include_unverified=False even when requested True.
    asst_search = api_client.post(
        "/v1/search",
        headers=_auth_headers(assistant_key),
        json={"q": "espresso", "container_tag": "acl", "include_unverified": True},
    )
    assert asst_search.status_code == 200
    assert [item["id"] for item in asst_search.json()["memories"]] == [str(mems["active"])]

    # App POST /v1/search keeps access to include_unverified=True.
    app_search = api_client.post(
        "/v1/search",
        headers=_auth_headers(app_key),
        json={"q": "espresso", "container_tag": "acl", "include_unverified": True},
    )
    assert app_search.status_code == 200
    assert {item["id"] for item in app_search.json()["memories"]} == {
        str(mems["active"]),
        str(mems["quarantined"]),
    }

    # Assistant GET /v1/memories forbids quarantined and rejected (403) while allowing active/superseded.
    for blocked_status in ("quarantined", "rejected"):
        blocked = api_client.get(
            "/v1/memories",
            headers=_auth_headers(assistant_key),
            params={"container_tag": "acl", "status": blocked_status},
        )
        assert blocked.status_code == 403
        assert blocked.json()["error"]["code"] == "forbidden_by_trust"

    for allowed_status in ("active", "superseded"):
        allowed = api_client.get(
            "/v1/memories",
            headers=_auth_headers(assistant_key),
            params={"container_tag": "acl", "status": allowed_status},
        )
        assert allowed.status_code == 200
        assert [item["id"] for item in allowed.json()["memories"]] == [str(mems[allowed_status])]

    for status_val in ("active", "quarantined", "superseded", "rejected"):
        app_list = api_client.get(
            "/v1/memories",
            headers=_auth_headers(app_key),
            params={"container_tag": "acl", "status": status_val},
        )
        assert app_list.status_code == 200
        assert [item["id"] for item in app_list.json()["memories"]] == [str(mems[status_val])]

    # Assistant GET /v1/memories/{id} forbids any non-active memory (403), app keeps access,
    # and cross-user reads still return 404 (never 403).
    assert (
        api_client.get(
            f"/v1/memories/{mems['active']}", headers=_auth_headers(assistant_key)
        ).status_code
        == 200
    )
    for non_active in ("quarantined", "superseded", "rejected"):
        asst_detail = api_client.get(
            f"/v1/memories/{mems[non_active]}", headers=_auth_headers(assistant_key)
        )
        assert asst_detail.status_code == 403
        assert asst_detail.json()["error"]["code"] == "forbidden_by_trust"

        app_detail = api_client.get(
            f"/v1/memories/{mems[non_active]}", headers=_auth_headers(app_key)
        )
        assert app_detail.status_code == 200

        other_detail = api_client.get(
            f"/v1/memories/{mems[non_active]}", headers=_auth_headers(other_app_key)
        )
        assert other_detail.status_code == 404
