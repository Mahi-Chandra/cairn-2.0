"""Tests for Phase 4 console pages (/about, batch review, supersession history) and Phase 5 hardening."""

import re
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import sessionmaker

from app.auth.keys import create_api_key
from app.auth.rate_limit import check_key_rate_limit, reset_rate_limiter
from app.config import EXPECTED_EMBED_DIM, get_settings
from app.db import get_engine, get_session_factory
from app.errors import RateLimitedError
from app.main import create_app
from app.models import Memory, User
from app.providers.factory import close_cached_provider
from tests.conftest import TEST_DATABASE_URL, truncate_all_tables
from tests.test_console import _extract_csrf, _login_via_mock_google

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


@pytest.fixture()
def console_client(db_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Yield a TestClient with Google OAuth configured, FakeProvider, and clean cairn_test."""
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-at-least-32-chars-long")
    monkeypatch.setenv("BASE_URL", "http://localhost:8787")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-google-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-google-client-secret")

    get_settings.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    close_cached_provider()
    reset_rate_limiter()
    truncate_all_tables(db_engine)
    try:
        with TestClient(create_app()) as client:
            yield client
    finally:
        reset_rate_limiter()
        close_cached_provider()
        get_session_factory.cache_clear()
        get_engine.cache_clear()
        get_settings.cache_clear()
        truncate_all_tables(db_engine)


def _unit_vec(idx: int = 0) -> list[float]:
    vec = [0.0] * EXPECTED_EMBED_DIM
    vec[idx] = 1.0
    return vec


def test_about_page_edit_forget_and_supersession_history(
    console_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/about groups active facts by attribute, shows superseded history & providers, supports edit."""
    _login_via_mock_google(
        console_client, monkeypatch, sub="sub-about", email="about@example.com", name="About"
    )

    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    with session_factory() as db:
        user = db.execute(select(User).where(User.email == "about@example.com")).scalar_one()
        active_loc = Memory(
            user_id=user.id,
            container_tag="default",
            fact="User lives in Pune.",
            kind="fact",
            attribute="location",
            subject="user",
            confidence=0.95,
            sensitive=False,
            embedding=_unit_vec(0),
            source="self_chat",
            client_source="claude_desktop",
            conversation_id="conv-about-1",
            declared_trust="medium",
            effective_trust="medium",
            status="active",
        )
        db.add(active_loc)
        db.flush()
        old_loc = Memory(
            user_id=user.id,
            container_tag="default",
            fact="User lived in Bhopal.",
            kind="fact",
            attribute="location",
            subject="user",
            confidence=0.95,
            sensitive=False,
            embedding=_unit_vec(1),
            source="self_chat",
            client_source="claude_desktop",
            conversation_id="conv-about-0",
            declared_trust="medium",
            effective_trust="medium",
            status="superseded",
            superseded_by=active_loc.id,
        )
        db.add(old_loc)
        db.commit()
        active_id = active_loc.id

    about_resp = console_client.get("/about")
    assert about_resp.status_code == 200
    assert "What Cairn Knows About You" in about_resp.text
    assert "Location (1)" in about_resp.text
    assert "User lives in Pune." in about_resp.text
    assert "Replaced" in about_resp.text
    assert "User lived in Bhopal." in about_resp.text
    assert "claude_desktop" in about_resp.text
    assert "conv-about-1" in about_resp.text
    assert "llm:fake" in about_resp.text
    assert "embeddings:fake" in about_resp.text

    csrf = _extract_csrf(about_resp.text)
    edit_resp = console_client.post(
        f"/memories/{active_id}/edit",
        data={"csrf_token": csrf, "fact": "User currently lives in Pune.", "next_path": "/about"},
        follow_redirects=False,
    )
    assert edit_resp.status_code == 303
    assert edit_resp.headers["location"] == "/about"

    with session_factory() as db:
        reloaded = db.get(Memory, active_id)
        assert reloaded is not None
        assert reloaded.fact == "User currently lives in Pune."


def test_review_batch_grouping_and_approve_batch_with_csrf(
    console_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/review groups quarantined items by source/conversation and supports CSRF batch approval."""
    _login_via_mock_google(
        console_client, monkeypatch, sub="sub-batch", email="batch@example.com", name="Batch"
    )
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    with session_factory() as db:
        user = db.execute(select(User).where(User.email == "batch@example.com")).scalar_one()
        for idx in range(3):
            db.add(
                Memory(
                    user_id=user.id,
                    container_tag="default",
                    fact=f"Exported fact {idx}.",
                    kind="fact",
                    attribute="other",
                    subject="user",
                    confidence=0.9,
                    sensitive=False,
                    embedding=_unit_vec(idx),
                    source="self_chat",
                    client_source="export",
                    conversation_id="export-conv-42",
                    declared_trust="medium",
                    effective_trust="medium",
                    status="quarantined",
                )
            )
        db.commit()

    review_resp = console_client.get("/review")
    assert review_resp.status_code == 200
    assert "Import · export-conv-42 (3)" in review_resp.text
    assert "Bulk approve batch" in review_resp.text
    assert "Available after Step 9" in review_resp.text

    csrf = _extract_csrf(review_resp.text)
    # Missing CSRF fails 403
    bad_batch = console_client.post(
        "/review/approve-batch",
        data={"client_source": "export", "conversation_id": "export-conv-42"},
        follow_redirects=False,
    )
    assert bad_batch.status_code == 403

    ok_batch = console_client.post(
        "/review/approve-batch",
        data={
            "csrf_token": csrf,
            "client_source": "export",
            "conversation_id": "export-conv-42",
        },
        follow_redirects=False,
    )
    assert ok_batch.status_code == 303

    with session_factory() as db:
        user = db.execute(select(User).where(User.email == "batch@example.com")).scalar_one()
        active_rows = list(
            db.execute(select(Memory).where(Memory.user_id == user.id, Memory.status == "active"))
            .scalars()
            .all()
        )
        assert len(active_rows) == 3


def test_session_version_revocation_and_db_rate_limit_buckets(
    console_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Revoking all sessions bumps User.session_version; DB rate limiter enforces per-key cap."""
    _login_via_mock_google(
        console_client, monkeypatch, sub="sub-rev", email="rev@example.com", name="Rev"
    )
    keys_resp = console_client.get("/keys")
    assert keys_resp.status_code == 200
    csrf = _extract_csrf(keys_resp.text)

    revoke_resp = console_client.post(
        "/sessions/revoke-all",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert revoke_resp.status_code == 303
    assert revoke_resp.headers["location"] == "/login"

    # Session is now invalid and redirects to /login
    after_resp = console_client.get("/keys", follow_redirects=False)
    assert after_resp.status_code == 303
    assert after_resp.headers["location"] == "/login"

    # Verify DB-backed rate limit across separate sessions (simulating two workers)
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    now_dt = datetime(2026, 11, 29, 12, 0, 10, tzinfo=UTC)
    with session_factory() as db1:
        user = db1.execute(select(User).where(User.email == "rev@example.com")).scalar_one()
        key_row, _ = create_api_key(
            db1,
            user_id=user.id,
            name="rl-key",
            kind="assistant",
            max_trust="low",
        )
        db1.commit()
        key_id = key_row.id

    with session_factory() as worker1_db:
        check_key_rate_limit(key_id, limit=2, db=worker1_db, now_dt=now_dt)
    with session_factory() as worker2_db:
        check_key_rate_limit(key_id, limit=2, db=worker2_db, now_dt=now_dt)
    with session_factory() as worker1_db, pytest.raises(RateLimitedError):
        check_key_rate_limit(key_id, limit=2, db=worker1_db, now_dt=now_dt)
