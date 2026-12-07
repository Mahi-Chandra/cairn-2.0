"""Tests for Section 6.4/6.5 async ingest idempotency, daily cap, retries, and Section 3 flow."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.auth.keys import Principal, create_api_key
from app.auth.rate_limit import reset_rate_limiter
from app.config import EXPECTED_EMBED_DIM, get_settings
from app.db import get_engine, get_session_factory
from app.main import create_app
from app.memory import service
from app.memory.worker import process_next_job, run_worker_drain
from app.models import Memory, RawInput, User
from app.providers.base import EmbedTask, ExtractedFact, JudgeVerdict, LLMUnavailableError
from app.providers.factory import close_cached_provider
from tests.conftest import TEST_DATABASE_URL, truncate_all_tables


class _AcceptanceProvider:
    def embed(self, texts: list[str], *, task: EmbedTask | None = None) -> list[list[float]]:
        del task
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.0] * EXPECTED_EMBED_DIM
            lower = text.lower()
            if "pune" in lower or "jaipur" in lower or "based" in lower:
                vec[0] = 1.0
            else:
                vec[1] = 1.0
            vectors.append(vec)
        return vectors

    def extract(self, text: str) -> list[ExtractedFact]:
        lower = text.lower()
        if "pune" in lower:
            return [
                ExtractedFact(
                    fact="User lives in Pune.",
                    kind="fact",
                    attribute="location",
                    confidence=0.95,
                    sensitive=False,
                    evidence="moved to Pune",
                )
            ]
        if "jaipur" in lower:
            return [
                ExtractedFact(
                    fact="User moved to Jaipur.",
                    kind="fact",
                    attribute="location",
                    confidence=0.95,
                    sensitive=False,
                    evidence="moved to Jaipur",
                )
            ]
        return []

    def judge(self, new_fact: str, existing_fact: str) -> JudgeVerdict:
        if new_fact == existing_fact:
            return "duplicate"
        return "unrelated"


def _make_self_chat_principal(db_session: Session, suffix: str) -> tuple[Principal, str]:
    user = User(
        google_sub=f"sub-{suffix}-{uuid.uuid4().hex[:8]}",
        email=f"{suffix}@example.com",
        name=suffix,
    )
    db_session.add(user)
    db_session.flush()
    key_row, raw_key = create_api_key(
        db_session,
        user_id=user.id,
        name="claude-desktop-self",
        kind="self_chat",
        max_trust="medium",
    )
    db_session.commit()
    return (
        Principal(
            user_id=user.id,
            key_id=key_row.id,
            key_kind="self_chat",
            max_trust="medium",
        ),
        raw_key,
    )


def test_idempotency_same_key_and_source_key_returns_original_job(db_session: Session) -> None:
    """Submitting the same (key_id, source_key) twice produces one RawInput job and one memory."""
    principal, _raw = _make_self_chat_principal(db_session, "idem-a")
    other_principal, _raw2 = _make_self_chat_principal(db_session, "idem-b")

    first = service.enqueue_ingest(
        db_session,
        principal=principal,
        text_value="I moved to Pune last month.",
        origin="typed_by_user",
        client_source="claude_desktop",
        conversation_id="conv-100",
        message_id="msg-1",
    )
    second = service.enqueue_ingest(
        db_session,
        principal=principal,
        text_value="I moved to Pune last month.",
        origin="typed_by_user",
        client_source="claude_desktop",
        conversation_id="conv-100",
        message_id="msg-1",
    )
    other_key_job = service.enqueue_ingest(
        db_session,
        principal=other_principal,
        text_value="I moved to Pune last month.",
        origin="typed_by_user",
        client_source="claude_desktop",
        conversation_id="conv-100",
        message_id="msg-1",
    )

    assert first.deduplicated is False
    assert second.deduplicated is True
    assert second.job_id == first.job_id
    assert other_key_job.deduplicated is False
    assert other_key_job.job_id != first.job_id

    processed = run_worker_drain(db_session, provider=_AcceptanceProvider())
    assert processed == 2

    mems_a = list(
        db_session.execute(select(Memory).where(Memory.user_id == principal.user_id))
        .scalars()
        .all()
    )
    assert len(mems_a) == 1
    assert mems_a[0].fact == "User lives in Pune."


def test_daily_cap_stores_pending_extraction_and_worker_retries_with_backoff(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Over-cap messages save as pending_extraction; failing jobs retry up to 5 attempts."""
    monkeypatch.setenv("EXTRACTION_DAILY_CAP_PER_KEY", "1")
    get_settings.cache_clear()
    try:
        principal, _ = _make_self_chat_principal(db_session, "cap-retry")
        t0 = datetime(2026, 11, 29, 10, 0, 0, tzinfo=UTC)

        job1 = service.enqueue_ingest(
            db_session,
            principal=principal,
            text_value="I moved to Pune last month.",
            origin="typed_by_user",
            client_source="claude_desktop",
            now=t0,
        )
        job2 = service.enqueue_ingest(
            db_session,
            principal=principal,
            text_value="I moved to Jaipur today.",
            origin="typed_by_user",
            client_source="claude_desktop",
            now=t0 + timedelta(seconds=5),
        )
        assert job1.status == "pending"
        assert job2.status == "pending_extraction"

        class _AlwaysUnavailableProvider(_AcceptanceProvider):
            def extract(self, text: str) -> list[ExtractedFact]:
                del text
                raise LLMUnavailableError("SENSITIVE_API_KEY_SECRET")

        # 5 failed attempts mark job1 as 'failed' with class name only.
        now = t0 + timedelta(seconds=10)
        for attempt_idx in range(5):
            assert process_next_job(
                db_session,
                provider=_AlwaysUnavailableProvider(),
                daily_cap=1,
                now=now,
            )
            row = db_session.get(RawInput, job1.job_id)
            assert row is not None
            assert row.attempts == attempt_idx + 1
            assert row.last_error == "LLMUnavailableError"
            assert "SENSITIVE_API_KEY_SECRET" not in (row.last_error or "")
            if attempt_idx < 4:
                assert row.status == "pending"
                now = now + timedelta(minutes=10)
            else:
                assert row.status == "failed"

        # Next UTC day resets daily cap and promotes job2 from pending_extraction -> completed.
        next_day = t0 + timedelta(days=1)
        assert process_next_job(
            db_session,
            provider=_AcceptanceProvider(),
            daily_cap=1,
            now=next_day,
        )
        row2 = db_session.get(RawInput, job2.job_id)
        assert row2 is not None
        assert row2.status == "completed"
    finally:
        get_settings.cache_clear()


def test_section_3_end_to_end_desktop_and_cli_acceptance(
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Section 3 target scenario: Desktop capture -> active -> search -> Jaipur -> CLI search."""
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-at-least-32-chars-long")
    get_settings.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    close_cached_provider()
    reset_rate_limiter()
    truncate_all_tables(db_engine)

    provider = _AcceptanceProvider()
    monkeypatch.setattr("app.mcp_server.server.get_cached_provider", lambda: provider)

    try:
        session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
        with session_factory() as db:
            user = User(
                google_sub="sub-sec3",
                email="sec3@example.com",
                name="Sec3 User",
            )
            db.add(user)
            db.flush()
            _, desktop_key = create_api_key(
                db,
                user_id=user.id,
                name="claude-desktop-self",
                kind="self_chat",
                max_trust="medium",
            )
            _, cli_key = create_api_key(
                db,
                user_id=user.id,
                name="claude-code-cli",
                kind="assistant",
                max_trust="low",
            )
            db.commit()

        with TestClient(create_app()) as client:
            # 1. Claude Desktop silently calls ingest for "I moved to Pune last month."
            ingest_1 = client.post(
                "/mcp",
                headers={
                    "Authorization": f"Bearer {desktop_key}",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "ingest",
                        "arguments": {
                            "text": "I moved to Pune last month.",
                            "origin": "typed_by_user",
                            "source": "claude_desktop",
                            "conversation_id": "desktop-conv-1",
                            "message_id": "msg-1",
                        },
                    },
                },
            )
            assert ingest_1.status_code == 200
            with session_factory() as db:
                assert run_worker_drain(db, provider=provider) == 1

            # 2. New chat searches Cairns -> finds Pune with client=claude_desktop
            search_1 = client.post(
                "/mcp",
                headers={
                    "Authorization": f"Bearer {desktop_key}",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "search", "arguments": {"q": "Where am I based?"}},
                },
            )
            text_1 = search_1.json()["result"]["content"][0]["text"]
            assert "User lives in Pune." in text_1
            assert "client=claude_desktop" in text_1

            # 3. User says "I've moved to Jaipur now." -> conflicts on attribute=location -> quarantined
            # and approved in console via S4 -> supersedes Pune!
            ingest_2 = client.post(
                "/mcp",
                headers={
                    "Authorization": f"Bearer {desktop_key}",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "ingest",
                        "arguments": {
                            "text": "I've moved to Jaipur now.",
                            "origin": "typed_by_user",
                            "source": "claude_desktop",
                            "conversation_id": "desktop-conv-2",
                            "message_id": "msg-2",
                        },
                    },
                },
            )
            assert ingest_2.status_code == 200
            with session_factory() as db:
                assert run_worker_drain(db, provider=provider) == 1
                q_row = db.execute(
                    select(Memory).where(Memory.user_id == user.id, Memory.status == "quarantined")
                ).scalar_one()
                assert q_row.fact == "User moved to Jaipur."
                assert (
                    service.approve_memory(
                        db,
                        provider=provider,
                        user_id=user.id,
                        memory_id=q_row.id,
                    )
                    == "active"
                )

            # 4. Claude Code CLI searches on its own key for the same user -> returns Jaipur!
            cli_search = client.post(
                "/mcp",
                headers={
                    "Authorization": f"Bearer {cli_key}",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "search", "arguments": {"q": "Where am I based?"}},
                },
            )
            cli_text = cli_search.json()["result"]["content"][0]["text"]
            assert "User moved to Jaipur." in cli_text
            assert "User lives in Pune." not in cli_text
    finally:
        reset_rate_limiter()
        close_cached_provider()
        get_session_factory.cache_clear()
        get_engine.cache_clear()
        get_settings.cache_clear()
        truncate_all_tables(db_engine)
