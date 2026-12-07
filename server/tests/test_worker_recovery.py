"""Tests for worker reliability, lease heartbeats, stale reaping, SIGTERM, and console requeue."""

import json
import re
import signal
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import FrameType
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from fastapi.testclient import TestClient
from joserfc import jwk, jwt
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.auth.google import create_google_oauth_client
from app.auth.keys import Principal, create_api_key
from app.auth.rate_limit import reset_rate_limiter
from app.config import EXPECTED_EMBED_DIM, get_settings
from app.db import get_engine, get_session_factory
from app.main import _sigterm_worker_stop, create_app
from app.memory import service
from app.memory import worker as worker_module
from app.memory.worker import (
    BackgroundIngestWorker,
    claim_next_pending_job,
    process_next_job,
    reap_stale_processing_jobs,
    refresh_job_heartbeat,
)
from app.models import Memory, MemoryEvent, RawInput, User
from app.providers.base import EmbedTask, ExtractedFact, JudgeVerdict, LLMUnavailableError
from app.providers.factory import close_cached_provider
from tests.conftest import TEST_DATABASE_URL, truncate_all_tables

_CSRF_RE = re.compile(r'name="csrf_token"\s+value="([^"]+)"')


class _RecoveryProvider:
    """Deterministic offline provider supporting optional blocking during extraction."""

    def __init__(
        self,
        *,
        started_event: threading.Event | None = None,
        release_event: threading.Event | None = None,
    ) -> None:
        self._started_event = started_event
        self._release_event = release_event

    def embed(self, texts: list[str], *, task: EmbedTask | None = None) -> list[list[float]]:
        del task
        vectors: list[list[float]] = []
        for _ in texts:
            vec = [0.0] * EXPECTED_EMBED_DIM
            vec[0] = 1.0
            vectors.append(vec)
        return vectors

    def extract(self, text: str) -> list[ExtractedFact]:
        if self._started_event is not None:
            self._started_event.set()
        if self._release_event is not None:
            assert self._release_event.wait(timeout=5.0), "Timed out waiting for release_event"
        return [
            ExtractedFact(
                fact="User recorded a deterministic recovery test fact.",
                kind="fact",
                attribute="other",
                confidence=0.95,
                sensitive=False,
                evidence=text[:80],
            )
        ]

    def judge(self, new_fact: str, existing_fact: str) -> JudgeVerdict:
        if new_fact == existing_fact:
            return "duplicate"
        return "unrelated"


def _make_principal(db_session: Session, suffix: str) -> tuple[Principal, str]:
    """Create a user + self_chat API key principal and commit it."""
    user = User(
        google_sub=f"sub-rec-{suffix}-{uuid.uuid4().hex[:8]}",
        email=f"{suffix}@example.com",
        name=suffix,
    )
    db_session.add(user)
    db_session.flush()
    key_row, raw_key = create_api_key(
        db_session,
        user_id=user.id,
        name=f"key-{suffix}",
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


def _extract_csrf(html: str) -> str:
    """Extract hidden csrf_token value from rendered console HTML."""
    match = _CSRF_RE.search(html)
    assert match is not None, "Expected hidden csrf_token input in HTML response"
    return match.group(1)


def _mock_google_transport(
    rsa_key: Any,
    *,
    sub: str,
    email: str,
    name: str,
) -> tuple[httpx2.MockTransport, dict[str, str]]:
    """Build an offline httpx2.MockTransport serving Google OIDC discovery, JWKS, and token."""
    captured: dict[str, str] = {}
    jwks_payload = {"keys": [rsa_key.as_dict(private=False)]}
    metadata_payload = {
        "issuer": "https://accounts.google.com",
        "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_endpoint": "https://oauth2.googleapis.com/token",
        "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs",
        "id_token_signing_alg_values_supported": ["RS256"],
    }

    def _handler(request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if url.startswith("https://accounts.google.com/.well-known/openid-configuration"):
            return httpx2.Response(200, json=metadata_payload)
        if url.startswith("https://www.googleapis.com/oauth2/v3/certs"):
            return httpx2.Response(200, json=jwks_payload)
        if url.startswith("https://oauth2.googleapis.com/token"):
            now = int(time.time())
            id_token = jwt.encode(
                {"alg": "RS256", "kid": rsa_key.kid},
                {
                    "iss": "https://accounts.google.com",
                    "aud": "test-google-client-id",
                    "sub": sub,
                    "email": email,
                    "email_verified": True,
                    "name": name,
                    "nonce": captured.get("nonce", ""),
                    "iat": now,
                    "exp": now + 300,
                },
                rsa_key,
            )
            return httpx2.Response(
                200,
                json={
                    "access_token": "mock-google-access-token",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                    "id_token": id_token,
                },
            )
        return httpx2.Response(404)

    return httpx2.MockTransport(_handler), captured


def _login_via_mock_google(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    *,
    sub: str,
    email: str,
    name: str,
) -> None:
    """Perform a full Authlib Google OAuth login flow against offline MockTransport."""
    rsa_key = jwk.RSAKey.generate_key(2048, auto_kid=True)
    transport, captured = _mock_google_transport(rsa_key, sub=sub, email=email, name=name)
    monkeypatch.setattr(
        "app.console.routes.create_google_oauth_client",
        lambda: create_google_oauth_client(transport=transport),
    )
    auth_start = client.get("/auth/google/login", follow_redirects=False)
    assert auth_start.status_code == 302
    query = parse_qs(urlparse(auth_start.headers["location"]).query)
    state = query["state"][0]
    captured["nonce"] = query["nonce"][0]

    callback_resp = client.get(
        "/auth/google/callback",
        params={"code": "auth-code-rec", "state": state},
        follow_redirects=False,
    )
    assert callback_resp.status_code == 303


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


def test_reaper_requeues_stale_processing_job_and_emits_content_free_event(
    db_session: Session,
) -> None:
    """Stale processing jobs are requeued with a content-free event (T10) and later drained."""
    principal, _ = _make_principal(db_session, "reap-requeue")
    t0 = datetime(2026, 11, 29, 12, 0, 0, tzinfo=UTC)
    secret_text = "SECRET_RAW_CONTENT do not leak"

    job = service.enqueue_ingest(
        db_session,
        principal=principal,
        text_value=secret_text,
        origin="typed_by_user",
        client_source="claude_desktop",
        now=t0 - timedelta(seconds=400),
    )
    claimed = claim_next_pending_job(
        db_session,
        worker_id="crashed-worker",
        now=t0 - timedelta(seconds=301),
    )
    assert claimed is not None
    assert claimed.status == "processing"
    assert claimed.locked_at == t0 - timedelta(seconds=301)
    assert claimed.locked_by == "crashed-worker"

    reaped = reap_stale_processing_jobs(db_session, stale_after_seconds=300, now=t0)
    assert reaped == 1

    db_session.expire_all()
    row = db_session.get(RawInput, job.job_id)
    assert row is not None
    assert row.status == "pending"
    assert row.attempts == 1
    assert row.locked_at is None
    assert row.locked_by is None
    assert row.last_error == "StaleProcessingReaped"

    events = list(
        db_session.execute(
            select(MemoryEvent).where(
                MemoryEvent.user_id == principal.user_id,
                MemoryEvent.event == "requeued",
            )
        )
        .scalars()
        .all()
    )
    assert len(events) == 1
    assert events[0].memory_id is None
    serialized_detail = json.dumps(events[0].detail)
    assert "SECRET_RAW_CONTENT" not in serialized_detail
    assert "do not leak" not in serialized_detail

    assert process_next_job(db_session, provider=_RecoveryProvider(), now=t0) is True
    db_session.expire_all()
    completed = db_session.get(RawInput, job.job_id)
    assert completed is not None
    assert completed.status == "completed"


def test_worker_stop_releases_in_flight_job_and_blocks_late_double_write(
    db_engine: Engine,
) -> None:
    """Stopping worker releases in-flight job; late completion raises JobLockLostError cleanly."""
    truncate_all_tables(db_engine)
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    started_event = threading.Event()
    release_provider_event = threading.Event()
    blocking_provider = _RecoveryProvider(
        started_event=started_event,
        release_event=release_provider_event,
    )

    try:
        with session_factory() as db:
            principal, _ = _make_principal(db, "stop-release")
            job = service.enqueue_ingest(
                db,
                principal=principal,
                text_value="I live in Bengaluru.",
                origin="typed_by_user",
                client_source="claude_desktop",
            )

        worker = BackgroundIngestWorker(
            session_factory=session_factory,
            provider=blocking_provider,
            daily_cap=0,
            poll_seconds=0.02,
            heartbeat_seconds=0.0,
            stale_lock_seconds=300,
            shutdown_grace_seconds=0.05,
        )
        worker.start()
        try:
            assert started_event.wait(timeout=5.0), "Worker did not start extraction in time"

            with session_factory() as db:
                in_flight = db.get(RawInput, job.job_id)
                assert in_flight is not None
                assert in_flight.status == "processing"
                assert in_flight.locked_at is not None
                assert in_flight.locked_by == worker.worker_id

            worker.stop(timeout=0.05)

            with session_factory() as db:
                released = db.get(RawInput, job.job_id)
                assert released is not None
                assert released.status == "pending"
                assert released.locked_at is None
                assert released.locked_by is None
                assert released.attempts == 0

                requeue_events = list(
                    db.execute(
                        select(MemoryEvent).where(
                            MemoryEvent.user_id == principal.user_id,
                            MemoryEvent.event == "requeued",
                        )
                    )
                    .scalars()
                    .all()
                )
                assert len(requeue_events) == 1
                assert requeue_events[0].memory_id is None
                assert requeue_events[0].detail.get("reason") == "worker_shutdown"
        finally:
            release_provider_event.set()
            if worker._thread is not None:
                worker._thread.join(timeout=5.0)
                assert not worker._thread.is_alive()

        with session_factory() as db:
            memories_before_drain = list(
                db.execute(select(Memory).where(Memory.user_id == principal.user_id))
                .scalars()
                .all()
            )
            assert memories_before_drain == []

            assert process_next_job(db, provider=_RecoveryProvider()) is True
            finished = db.get(RawInput, job.job_id)
            assert finished is not None
            assert finished.status == "completed"
            memories_after_drain = list(
                db.execute(select(Memory).where(Memory.user_id == principal.user_id))
                .scalars()
                .all()
            )
            assert len(memories_after_drain) == 1
    finally:
        truncate_all_tables(db_engine)


def test_sigterm_handler_releases_worker_job(db_engine: Engine) -> None:
    """_sigterm_worker_stop installs SIGTERM handler, stops worker, and chains prior handler."""
    truncate_all_tables(db_engine)
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    started_event = threading.Event()
    release_provider_event = threading.Event()
    blocking_provider = _RecoveryProvider(
        started_event=started_event,
        release_event=release_provider_event,
    )

    with session_factory() as db:
        principal, _ = _make_principal(db, "sigterm")
        job = service.enqueue_ingest(
            db,
            principal=principal,
            text_value="SIGTERM should release this job cleanly.",
            origin="typed_by_user",
            client_source="claude_desktop",
        )

    worker = BackgroundIngestWorker(
        session_factory=session_factory,
        provider=blocking_provider,
        daily_cap=0,
        poll_seconds=0.02,
        heartbeat_seconds=0.0,
        stale_lock_seconds=300,
        shutdown_grace_seconds=0.05,
    )

    chained_signals: list[int] = []

    def _previous_handler(signum: int, _frame: FrameType | None) -> None:
        chained_signals.append(signum)

    original_handler = signal.getsignal(signal.SIGTERM)
    worker.start()
    try:
        assert started_event.wait(timeout=5.0), "Worker did not claim job before SIGTERM"
        signal.signal(signal.SIGTERM, _previous_handler)
        with _sigterm_worker_stop(worker, grace_seconds=0.05):
            assert signal.getsignal(signal.SIGTERM) is not _previous_handler
            signal.raise_signal(signal.SIGTERM)

            assert chained_signals == [signal.SIGTERM]
            with session_factory() as db:
                row = db.get(RawInput, job.job_id)
                assert row is not None
                assert row.status == "pending"
                assert row.locked_at is None
                assert row.locked_by is None
                assert row.attempts == 0

                event = db.execute(
                    select(MemoryEvent).where(
                        MemoryEvent.user_id == principal.user_id,
                        MemoryEvent.event == "requeued",
                    )
                ).scalar_one()
                assert event.memory_id is None
                assert event.detail.get("reason") == "worker_shutdown"

        assert signal.getsignal(signal.SIGTERM) is _previous_handler
    finally:
        release_provider_event.set()
        worker.stop(timeout=5.0)
        signal.signal(signal.SIGTERM, original_handler)
        truncate_all_tables(db_engine)


def test_five_failures_and_five_reaps_move_job_to_failed_with_reason(
    db_session: Session,
) -> None:
    """Both 5 stale reaps and 5 LLMUnavailableError failures move jobs to failed + job_failed."""
    principal, _ = _make_principal(db_session, "five-fails")
    t0 = datetime(2026, 11, 29, 14, 0, 0, tzinfo=UTC)

    # (a) Stale processing job with attempts=4 reaped once -> failed + StaleProcessingTimeout.
    stale_job = RawInput(
        user_id=principal.user_id,
        key_id=principal.key_id,
        container_tag="default",
        content="Stale secret payload",
        declared_source="user_message",
        status="processing",
        attempts=4,
        locked_at=t0 - timedelta(seconds=301),
        locked_by="dead-worker",
    )
    db_session.add(stale_job)
    db_session.commit()
    stale_job_id = stale_job.id

    assert reap_stale_processing_jobs(db_session, stale_after_seconds=300, now=t0) == 1
    db_session.expire_all()
    stale_row = db_session.get(RawInput, stale_job_id)
    assert stale_row is not None
    assert stale_row.status == "failed"
    assert stale_row.attempts == 5
    assert stale_row.next_attempt_at is None
    assert stale_row.locked_at is None
    assert stale_row.locked_by is None
    assert stale_row.last_error == "StaleProcessingTimeout"

    reap_failed_event = db_session.execute(
        select(MemoryEvent).where(
            MemoryEvent.user_id == principal.user_id,
            MemoryEvent.event == "job_failed",
        )
    ).scalar_one()
    assert reap_failed_event.memory_id is None
    assert reap_failed_event.detail.get("raw_input_id") == str(stale_job_id)
    assert reap_failed_event.detail.get("attempts") == 5

    # (b) Extraction provider raising LLMUnavailableError across 5 process_next_job cycles.
    class _UnavailableProvider(_RecoveryProvider):
        def extract(self, text: str) -> list[ExtractedFact]:
            del text
            raise LLMUnavailableError("SECRET_PROVIDER_TOKEN")

    retry_job = service.enqueue_ingest(
        db_session,
        principal=principal,
        text_value="Will fail five times.",
        origin="typed_by_user",
        client_source="claude_desktop",
        now=t0,
    )

    now = t0 + timedelta(seconds=10)
    for idx in range(5):
        assert (
            process_next_job(
                db_session,
                provider=_UnavailableProvider(),
                now=now,
                run_reaper=False,
            )
            is True
        )
        now += timedelta(minutes=10)
        db_session.expire_all()
        row = db_session.get(RawInput, retry_job.job_id)
        assert row is not None
        assert row.attempts == idx + 1
        assert row.last_error == "LLMUnavailableError"
        assert row.locked_at is None
        assert row.locked_by is None
        if idx < 4:
            assert row.status == "pending"
        else:
            assert row.status == "failed"
            assert row.next_attempt_at is None

    failed_events = list(
        db_session.execute(
            select(MemoryEvent).where(
                MemoryEvent.user_id == principal.user_id,
                MemoryEvent.event == "job_failed",
            )
        )
        .scalars()
        .all()
    )
    retry_failed_events = [
        ev for ev in failed_events if ev.detail.get("raw_input_id") == str(retry_job.job_id)
    ]
    assert len(retry_failed_events) == 1
    assert retry_failed_events[0].memory_id is None
    assert retry_failed_events[0].detail.get("attempts") == 5
    assert "SECRET_PROVIDER_TOKEN" not in json.dumps(retry_failed_events[0].detail)


def test_reaper_never_touches_live_heartbeating_job(
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Live worker heartbeats advance locked_at and prevent reaping; wrong worker cannot refresh."""
    truncate_all_tables(db_engine)
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)

    try:
        # (a) BackgroundIngestWorker heartbeat advances locked_at and prevents reaper interference.
        with session_factory() as db:
            principal, _ = _make_principal(db, "heartbeat-live")
            job = service.enqueue_ingest(
                db,
                principal=principal,
                text_value="Long running extraction with live heartbeat.",
                origin="typed_by_user",
                client_source="claude_desktop",
            )

        started_event = threading.Event()
        release_provider_event = threading.Event()
        heartbeat_seen_event = threading.Event()
        real_refresh = worker_module.refresh_job_heartbeat

        def _spied_refresh(
            db: Session,
            *,
            job_id: uuid.UUID,
            worker_id: str,
            now: datetime | None = None,
        ) -> bool:
            ok = real_refresh(db, job_id=job_id, worker_id=worker_id, now=now)
            if ok and job_id == job.job_id:
                heartbeat_seen_event.set()
            return ok

        monkeypatch.setattr(worker_module, "refresh_job_heartbeat", _spied_refresh)

        worker = BackgroundIngestWorker(
            session_factory=session_factory,
            provider=_RecoveryProvider(
                started_event=started_event,
                release_event=release_provider_event,
            ),
            daily_cap=0,
            poll_seconds=0.02,
            heartbeat_seconds=0.03,
            stale_lock_seconds=300,
            shutdown_grace_seconds=5.0,
        )
        worker.start()
        try:
            assert started_event.wait(timeout=5.0), "Worker did not start extraction"
            with session_factory() as db:
                row_before = db.get(RawInput, job.job_id)
                assert row_before is not None
                assert row_before.locked_at is not None
                locked_at_before = row_before.locked_at

            heartbeat_seen_event.clear()
            assert heartbeat_seen_event.wait(timeout=5.0), "Expected worker heartbeat refresh"

            with session_factory() as db:
                row_after = db.get(RawInput, job.job_id)
                assert row_after is not None
                assert row_after.locked_at is not None
                assert row_after.locked_at > locked_at_before

                assert reap_stale_processing_jobs(db, stale_after_seconds=300) == 0
                db.expire_all()
                still_processing = db.get(RawInput, job.job_id)
                assert still_processing is not None
                assert still_processing.status == "processing"

            release_provider_event.set()
        finally:
            release_provider_event.set()
            worker.stop(timeout=5.0)

        with session_factory() as db:
            completed = db.get(RawInput, job.job_id)
            assert completed is not None
            assert completed.status == "completed"

        # (b) Direct refresh_job_heartbeat checks worker ownership and prevents reaping.
        t0 = datetime(2026, 11, 29, 16, 0, 0, tzinfo=UTC)
        with session_factory() as db:
            direct_job = service.enqueue_ingest(
                db,
                principal=principal,
                text_value="Direct heartbeat ownership check.",
                origin="typed_by_user",
                client_source="claude_desktop",
                now=t0 - timedelta(seconds=260),
            )
            claimed = claim_next_pending_job(
                db,
                worker_id="owner-worker",
                now=t0 - timedelta(seconds=250),
            )
            assert claimed is not None

            assert (
                refresh_job_heartbeat(
                    db,
                    job_id=direct_job.job_id,
                    worker_id="intruder-worker",
                    now=t0,
                )
                is False
            )
            db.expire_all()
            unchanged = db.get(RawInput, direct_job.job_id)
            assert unchanged is not None
            assert unchanged.locked_at == t0 - timedelta(seconds=250)

            assert (
                refresh_job_heartbeat(
                    db,
                    job_id=direct_job.job_id,
                    worker_id="owner-worker",
                    now=t0,
                )
                is True
            )
            db.expire_all()
            refreshed = db.get(RawInput, direct_job.job_id)
            assert refreshed is not None
            assert refreshed.locked_at == t0

            assert (
                reap_stale_processing_jobs(
                    db,
                    stale_after_seconds=300,
                    now=t0 + timedelta(seconds=200),
                )
                == 0
            )
            db.expire_all()
            still_alive = db.get(RawInput, direct_job.job_id)
            assert still_alive is not None
            assert still_alive.status == "processing"
    finally:
        truncate_all_tables(db_engine)


def test_console_raw_inputs_operational_columns_and_requeue_csrf_t7_t10_t11(
    console_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Console /raw-inputs shows operational columns and enforces CSRF, T7, T10, T11 on requeue."""
    _login_via_mock_google(
        console_client,
        monkeypatch,
        sub="sub-requeue-owner",
        email="owner-requeue@example.com",
        name="Owner",
    )
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    now = datetime(2026, 11, 29, 18, 0, 0, tzinfo=UTC)
    secret_raw = "SECRET_FAILED_RAW_INPUT_DO_NOT_LEAK"

    with session_factory() as db:
        owner = db.execute(select(User).where(User.google_sub == "sub-requeue-owner")).scalar_one()
        other = User(
            google_sub="sub-requeue-other",
            email="other-requeue@example.com",
            name="Other",
        )
        db.add(other)
        db.flush()

        _, api_key_raw = create_api_key(
            db,
            user_id=owner.id,
            name="rest-key",
            kind="self_chat",
            max_trust="medium",
        )

        failed_raw = RawInput(
            user_id=owner.id,
            container_tag="notes",
            content=secret_raw,
            declared_source="user_message",
            status="failed",
            attempts=5,
            last_error="LLMUnavailableError",
            created_at=now,
        )
        processing_raw = RawInput(
            user_id=owner.id,
            container_tag="notes",
            content="Currently processing job.",
            declared_source="user_message",
            status="processing",
            attempts=1,
            locked_at=now,
            locked_by="worker:test:1",
            created_at=now - timedelta(minutes=1),
        )
        other_raw = RawInput(
            user_id=other.id,
            container_tag="notes",
            content="Other user failed job.",
            declared_source="user_message",
            status="failed",
            attempts=5,
            last_error="LLMUnavailableError",
            created_at=now,
        )
        db.add_all([failed_raw, processing_raw, other_raw])
        db.commit()
        failed_id = failed_raw.id
        other_id = other_raw.id
        owner_id = owner.id

    page = console_client.get("/raw-inputs")
    assert page.status_code == 200
    assert "<th>Status</th>" in page.text
    assert "<th>Attempts</th>" in page.text
    assert "<th>Locked at</th>" in page.text
    assert "LLMUnavailableError" in page.text
    assert f'action="/raw-inputs/{failed_id}/requeue"' in page.text
    assert ">Requeue</button>" in page.text
    csrf = _extract_csrf(page.text)

    # Missing or wrong CSRF returns 403.
    assert (
        console_client.post(
            f"/raw-inputs/{failed_id}/requeue",
            data={},
            follow_redirects=False,
        ).status_code
        == 403
    )
    assert (
        console_client.post(
            f"/raw-inputs/{failed_id}/requeue",
            data={"csrf_token": "wrong-csrf"},
            follow_redirects=False,
        ).status_code
        == 403
    )

    # Cross-user requeue returns 404 (Rule T11).
    assert (
        console_client.post(
            f"/raw-inputs/{other_id}/requeue",
            data={"csrf_token": csrf},
            follow_redirects=False,
        ).status_code
        == 404
    )

    # Rule T7: REST API cannot requeue raw inputs.
    rest_resp = console_client.post(
        f"/v1/ingest/{failed_id}/requeue",
        headers={"Authorization": f"Bearer {api_key_raw}"},
    )
    assert rest_resp.status_code in (404, 405)

    # Owner requeue resets failed job and records content-free MemoryEvent (Rule T10).
    ok_resp = console_client.post(
        f"/raw-inputs/{failed_id}/requeue",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert ok_resp.status_code == 303
    assert ok_resp.headers["location"] == "/raw-inputs"

    with session_factory() as db:
        requeued = db.get(RawInput, failed_id)
        assert requeued is not None
        assert requeued.status == "pending"
        assert requeued.attempts == 0
        assert requeued.locked_at is None
        assert requeued.locked_by is None
        assert requeued.last_error is None

        events = list(
            db.execute(
                select(MemoryEvent).where(
                    MemoryEvent.user_id == owner_id,
                    MemoryEvent.event == "requeued",
                )
            )
            .scalars()
            .all()
        )
        assert len(events) == 1
        assert events[0].memory_id is None
        detail_json = json.dumps(events[0].detail)
        assert "SECRET_FAILED_RAW_INPUT_DO_NOT_LEAK" not in detail_json
        assert events[0].detail.get("raw_input_id") == str(failed_id)
        assert events[0].detail.get("previous_status") == "failed"
        assert events[0].detail.get("previous_attempts") == 5

        # Revoke active session in DB (keeping session cookie CSRF valid) -> 303 /login.
        owner_row = db.get(User, owner_id)
        assert owner_row is not None
        owner_row.session_version += 1
        db.commit()

    unauth_redir = console_client.post(
        f"/raw-inputs/{failed_id}/requeue",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert unauth_redir.status_code == 303
    assert unauth_redir.headers["location"] == "/login"
