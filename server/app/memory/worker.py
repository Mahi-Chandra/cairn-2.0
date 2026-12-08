"""Database-backed background worker for async raw_inputs extraction jobs (Section 6.4)."""

import logging
import os
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import CursorResult, func, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.memory.pipeline import (
    JobLockLostError,
    process_raw_input_extraction,
    schedule_raw_input_retry,
)
from app.memory.policy import KeyKind, TrustLevel
from app.models import ApiKey, MemoryEvent, RawInput
from app.providers.base import LLMProvider

logger = logging.getLogger(__name__)


def default_worker_id() -> str:
    """Return a unique worker identifier for lease ownership."""
    return f"worker:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def promote_capped_jobs(db: Session, *, daily_cap: int, now: datetime | None = None) -> int:
    """Promote pending_extraction jobs back to pending when their key is under daily cap."""
    current_time = now if now is not None else datetime.now(UTC)
    if daily_cap <= 0:
        res = db.execute(
            update(RawInput)
            .where(RawInput.status == "pending_extraction")
            .values(status="pending", next_attempt_at=current_time)
        )
        db.commit()
        return int(res.rowcount or 0) if isinstance(res, CursorResult) else 0

    day_start = current_time.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    capped_keys = db.execute(
        select(RawInput.key_id)
        .where(RawInput.status == "pending_extraction", RawInput.key_id.is_not(None))
        .distinct()
    ).scalars()

    promoted = 0
    for key_id in capped_keys:
        if key_id is None:
            continue
        used_today = int(
            db.execute(
                select(func.count(RawInput.id)).where(
                    RawInput.key_id == key_id,
                    RawInput.created_at >= day_start,
                    RawInput.status != "pending_extraction",
                )
            ).scalar_one()
        )
        remaining = daily_cap - used_today
        if remaining <= 0:
            continue
        due_ids = list(
            db.execute(
                select(RawInput.id)
                .where(RawInput.key_id == key_id, RawInput.status == "pending_extraction")
                .order_by(RawInput.created_at.asc(), RawInput.id.asc())
                .limit(remaining)
            ).scalars()
        )
        if due_ids:
            db.execute(
                update(RawInput)
                .where(RawInput.id.in_(due_ids))
                .values(status="pending", next_attempt_at=current_time)
            )
            promoted += len(due_ids)
    if promoted > 0:
        db.commit()
    return promoted


def claim_next_pending_job(
    db: Session,
    *,
    worker_id: str | None = None,
    now: datetime | None = None,
) -> RawInput | None:
    """Claim one due pending raw_input row using FOR UPDATE SKIP LOCKED."""
    current_time = now if now is not None else datetime.now(UTC)
    resolved_worker_id = worker_id if worker_id is not None else default_worker_id()
    row = db.execute(
        select(RawInput)
        .where(
            RawInput.status == "pending",
            or_(RawInput.next_attempt_at.is_(None), RawInput.next_attempt_at <= current_time),
        )
        .order_by(RawInput.created_at.asc(), RawInput.id.asc())
        .with_for_update(skip_locked=True)
        .limit(1)
    ).scalar_one_or_none()
    if row is None:
        return None
    row.status = "processing"
    row.locked_at = current_time
    row.locked_by = resolved_worker_id
    db.commit()
    db.refresh(row)
    return row


def refresh_job_heartbeat(
    db: Session,
    *,
    job_id: uuid.UUID,
    worker_id: str,
    now: datetime | None = None,
) -> bool:
    """Extend the lease timestamp for an active processing job owned by worker_id."""
    current_time = now if now is not None else datetime.now(UTC)
    res = db.execute(
        update(RawInput)
        .where(
            RawInput.id == job_id,
            RawInput.status == "processing",
            RawInput.locked_by == worker_id,
        )
        .values(locked_at=current_time)
    )
    db.commit()
    return isinstance(res, CursorResult) and int(res.rowcount or 0) > 0


def reap_stale_processing_jobs(
    db: Session,
    *,
    stale_after_seconds: int = 300,
    max_attempts: int = 5,
    now: datetime | None = None,
) -> int:
    """Requeue or fail processing jobs whose lease has expired (T10 content-free events)."""
    current_time = now if now is not None else datetime.now(UTC)
    cutoff = current_time - timedelta(seconds=stale_after_seconds)
    stale_rows = list(
        db.execute(
            select(RawInput)
            .where(
                RawInput.status == "processing",
                or_(RawInput.locked_at.is_(None), RawInput.locked_at < cutoff),
            )
            .order_by(RawInput.locked_at.asc().nulls_first(), RawInput.id.asc())
            .with_for_update(skip_locked=True)
        ).scalars()
    )
    if not stale_rows:
        return 0

    for row in stale_rows:
        row.attempts += 1
        row.locked_at = None
        row.locked_by = None
        if row.attempts >= max_attempts:
            row.status = "failed"
            row.next_attempt_at = None
            row.last_error = "StaleProcessingTimeout"
            db.add(
                MemoryEvent(
                    user_id=row.user_id,
                    memory_id=None,
                    event="job_failed",
                    actor="system:reaper",
                    detail={
                        "raw_input_id": str(row.id),
                        "attempts": row.attempts,
                        "reason": "stale_processing_timeout",
                    },
                )
            )
        else:
            row.status = "pending"
            row.next_attempt_at = current_time
            row.last_error = "StaleProcessingReaped"
            db.add(
                MemoryEvent(
                    user_id=row.user_id,
                    memory_id=None,
                    event="requeued",
                    actor="system:reaper",
                    detail={
                        "raw_input_id": str(row.id),
                        "attempts": row.attempts,
                        "reason": "stale_processing_timeout",
                    },
                )
            )

    db.commit()
    return len(stale_rows)


def release_worker_jobs(
    db: Session,
    *,
    worker_id: str,
    job_id: uuid.UUID | None = None,
    reason: str = "worker_shutdown",
    now: datetime | None = None,
) -> int:
    """Gracefully requeue processing jobs held by worker_id without incrementing attempts."""
    current_time = now if now is not None else datetime.now(UTC)
    stmt = (
        select(RawInput)
        .where(RawInput.status == "processing", RawInput.locked_by == worker_id)
        .order_by(RawInput.created_at.asc(), RawInput.id.asc())
        .with_for_update(skip_locked=True)
    )
    if job_id is not None:
        stmt = stmt.where(RawInput.id == job_id)

    rows = list(db.execute(stmt).scalars())
    if not rows:
        return 0

    for row in rows:
        row.status = "pending"
        row.locked_at = None
        row.locked_by = None
        row.next_attempt_at = current_time
        db.add(
            MemoryEvent(
                user_id=row.user_id,
                memory_id=None,
                event="requeued",
                actor="system:shutdown",
                detail={
                    "raw_input_id": str(row.id),
                    "attempts": row.attempts,
                    "reason": reason,
                },
            )
        )

    db.commit()
    return len(rows)


def _fetch_job_for_update(db: Session, job_id: uuid.UUID) -> RawInput | None:
    """Fetch a RawInput row with FOR UPDATE bypassing stale identity-map scalar cache."""
    return db.execute(
        select(RawInput)
        .where(RawInput.id == job_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    ).scalar_one_or_none()


def _start_heartbeat_thread(
    *,
    session_factory: sessionmaker[Session],
    job_id: uuid.UUID,
    worker_id: str,
    heartbeat_seconds: float,
) -> tuple[threading.Event, threading.Thread]:
    """Start a daemon thread that refreshes locked_at until stopped or ownership is lost."""
    stop_event = threading.Event()

    def _heartbeat_loop() -> None:
        while not stop_event.wait(heartbeat_seconds):
            hb_db = session_factory()
            try:
                still_owned = refresh_job_heartbeat(
                    hb_db,
                    job_id=job_id,
                    worker_id=worker_id,
                )
                if not still_owned:
                    break
            except Exception as exc:  # noqa: BLE001
                hb_db.rollback()
                logger.warning(
                    "Worker heartbeat failed job_id=%s error=%s",
                    job_id,
                    type(exc).__name__,
                )
            finally:
                hb_db.close()

    thread = threading.Thread(
        target=_heartbeat_loop,
        name=f"cairn-heartbeat-{job_id}",
        daemon=True,
    )
    thread.start()
    return stop_event, thread


def process_next_job(
    db: Session,
    *,
    provider: LLMProvider,
    daily_cap: int = 0,
    now: datetime | None = None,
    worker_id: str | None = None,
    session_factory: sessionmaker[Session] | None = None,
    heartbeat_seconds: float = 30.0,
    stale_after_seconds: int = 300,
    run_reaper: bool = True,
    on_job_claimed: Callable[[uuid.UUID | None], None] | None = None,
) -> bool:
    """Claim and process a single pending extraction job; return True if a job was claimed."""
    current_time = now if now is not None else datetime.now(UTC)
    resolved_worker_id = worker_id if worker_id is not None else default_worker_id()

    if run_reaper:
        reap_stale_processing_jobs(
            db,
            stale_after_seconds=stale_after_seconds,
            now=current_time,
        )

    promote_capped_jobs(db, daily_cap=daily_cap, now=current_time)
    job = claim_next_pending_job(db, worker_id=resolved_worker_id, now=current_time)
    if job is None:
        return False

    if on_job_claimed is not None:
        on_job_claimed(job.id)

    key_kind: KeyKind = "assistant"
    key_max_trust: TrustLevel = "low"
    if job.key_id is not None:
        key_row = db.get(ApiKey, job.key_id)
        if key_row is not None and key_row.revoked_at is None:
            key_kind = cast(KeyKind, key_row.kind)
            key_max_trust = cast(TrustLevel, key_row.max_trust)

    hb_stop: threading.Event | None = None
    hb_thread: threading.Thread | None = None
    if session_factory is not None and heartbeat_seconds > 0:
        hb_stop, hb_thread = _start_heartbeat_thread(
            session_factory=session_factory,
            job_id=job.id,
            worker_id=resolved_worker_id,
            heartbeat_seconds=heartbeat_seconds,
        )

    try:
        result = process_raw_input_extraction(
            db,
            raw_input=job,
            provider=provider,
            key_kind=key_kind,
            key_max_trust=key_max_trust,
            expected_worker_id=resolved_worker_id,
        )
        refreshed = _fetch_job_for_update(db, job.id)
        if (
            refreshed is not None
            and refreshed.status == "processing"
            and refreshed.locked_by == resolved_worker_id
        ):
            refreshed.status = "completed"
            refreshed.processed_at = current_time
            refreshed.last_error = None
            refreshed.locked_at = None
            refreshed.locked_by = None
            refreshed.extraction_counts = result.counts.model_dump()
            db.commit()
        else:
            db.rollback()
    except JobLockLostError:
        db.rollback()
        logger.warning(
            "Async ingest job lost lock job_id=%s worker_id=%s",
            job.id,
            resolved_worker_id,
        )
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        error_name = type(exc).__name__
        logger.warning("Async ingest job failed job_id=%s error=%s", job.id, error_name)
        refreshed = _fetch_job_for_update(db, job.id)
        if (
            refreshed is not None
            and refreshed.status == "processing"
            and refreshed.locked_by == resolved_worker_id
        ):
            schedule_raw_input_retry(
                db,
                raw_input=refreshed,
                error_name=error_name,
                now=current_time,
            )
        else:
            db.rollback()
    finally:
        if hb_stop is not None:
            hb_stop.set()
        if hb_thread is not None and hb_thread.is_alive():
            hb_thread.join(timeout=1.0)
        if on_job_claimed is not None:
            on_job_claimed(None)

    return True


def run_worker_drain(
    db: Session,
    *,
    provider: LLMProvider,
    daily_cap: int = 0,
    max_jobs: int = 100,
    now: datetime | None = None,
    worker_id: str | None = None,
) -> int:
    """Process up to max_jobs pending jobs synchronously and return count processed."""
    processed = 0
    while processed < max_jobs and process_next_job(
        db,
        provider=provider,
        daily_cap=daily_cap,
        now=now,
        worker_id=worker_id,
    ):
        processed += 1
    return processed


class BackgroundIngestWorker:
    """Background daemon polling Postgres raw_inputs queue between restarts."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        provider: LLMProvider,
        daily_cap: int,
        poll_seconds: float = 1.0,
        worker_id: str | None = None,
        heartbeat_seconds: float = 30.0,
        stale_lock_seconds: int = 300,
        reaper_interval_seconds: float = 60.0,
        shutdown_grace_seconds: float = 2.0,
    ) -> None:
        self._session_factory = session_factory
        self._provider = provider
        self._daily_cap = daily_cap
        self._poll_seconds = poll_seconds
        self._worker_id = worker_id if worker_id is not None else default_worker_id()
        self._heartbeat_seconds = heartbeat_seconds
        self._stale_lock_seconds = stale_lock_seconds
        self._reaper_interval_seconds = reaper_interval_seconds
        self._shutdown_grace_seconds = shutdown_grace_seconds
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state_lock = threading.Lock()
        self._active_job_id: uuid.UUID | None = None
        self._last_heartbeat_at: datetime | None = None

    @property
    def worker_id(self) -> str:
        """Return this worker instance's lease identifier."""
        return self._worker_id

    @property
    def active_job_id(self) -> uuid.UUID | None:
        """Return the currently claimed job ID, if any."""
        with self._state_lock:
            return self._active_job_id

    def last_heartbeat_age_seconds(self, *, now: datetime | None = None) -> float | None:
        """Return seconds elapsed since the last worker loop heartbeat, or None if not active."""
        with self._state_lock:
            if self._last_heartbeat_at is None:
                return None
            current_time = now if now is not None else datetime.now(UTC)
            return max(0.0, round((current_time - self._last_heartbeat_at).total_seconds(), 3))

    def _set_active_job_id(self, job_id: uuid.UUID | None) -> None:
        with self._state_lock:
            self._active_job_id = job_id

    def _record_heartbeat(self) -> None:
        with self._state_lock:
            self._last_heartbeat_at = datetime.now(UTC)

    def start(self) -> None:
        """Start the background worker thread."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._record_heartbeat()
        self._thread = threading.Thread(
            target=self._run_loop, name="cairn-ingest-worker", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float | None = None) -> None:
        """Signal stop, wait up to grace period, and release any stranded processing jobs."""
        resolved_timeout = timeout if timeout is not None else self._shutdown_grace_seconds
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=resolved_timeout)
        with self._state_lock:
            self._last_heartbeat_at = None
        self._release_stranded_jobs()

    def _release_stranded_jobs(self) -> None:
        db = self._session_factory()
        try:
            with self._state_lock:
                active_job_id = self._active_job_id
            released = release_worker_jobs(
                db,
                worker_id=self._worker_id,
                reason="worker_shutdown",
            )
            if released > 0:
                logger.info(
                    "Released stranded ingest jobs count=%d active_job_id=%s",
                    released,
                    active_job_id,
                )
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            logger.warning("Failed releasing stranded jobs error=%s", type(exc).__name__)
        finally:
            db.close()

    def _run_reaper_once(self) -> None:
        db = self._session_factory()
        try:
            reaped = reap_stale_processing_jobs(
                db,
                stale_after_seconds=self._stale_lock_seconds,
            )
            if reaped > 0:
                logger.info("Reaped stale ingest jobs count=%d", reaped)
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            logger.warning("Worker reaper failed error=%s", type(exc).__name__)
        finally:
            db.close()

    def _run_loop(self) -> None:
        self._run_reaper_once()
        last_reaper_at = time.monotonic()

        while not self._stop_event.is_set():
            self._record_heartbeat()
            now_mono = time.monotonic()
            if now_mono - last_reaper_at >= self._reaper_interval_seconds:
                self._run_reaper_once()
                last_reaper_at = now_mono

            did_work = False
            db = self._session_factory()
            try:
                did_work = process_next_job(
                    db,
                    provider=self._provider,
                    daily_cap=self._daily_cap,
                    worker_id=self._worker_id,
                    session_factory=self._session_factory,
                    heartbeat_seconds=self._heartbeat_seconds,
                    stale_after_seconds=self._stale_lock_seconds,
                    run_reaper=False,
                    on_job_claimed=self._set_active_job_id,
                )
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                logger.warning("Worker poll cycle failed error=%s", type(exc).__name__)
            finally:
                self._set_active_job_id(None)
                db.close()

            if not did_work:
                self._stop_event.wait(self._poll_seconds)
