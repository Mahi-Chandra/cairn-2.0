"""Database-backed background worker for async raw_inputs extraction jobs (Section 6.4)."""

import logging
import threading
from datetime import UTC, datetime
from typing import cast

from sqlalchemy import CursorResult, func, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.memory.pipeline import (
    process_raw_input_extraction,
    schedule_raw_input_retry,
)
from app.memory.policy import KeyKind, TrustLevel
from app.models import ApiKey, RawInput
from app.providers.base import LLMProvider

logger = logging.getLogger(__name__)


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


def claim_next_pending_job(db: Session, *, now: datetime | None = None) -> RawInput | None:
    """Claim one due pending raw_input row using FOR UPDATE SKIP LOCKED."""
    current_time = now if now is not None else datetime.now(UTC)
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
    db.commit()
    db.refresh(row)
    return row


def process_next_job(
    db: Session,
    *,
    provider: LLMProvider,
    daily_cap: int = 0,
    now: datetime | None = None,
) -> bool:
    """Claim and process a single pending extraction job; return True if a job was claimed."""
    current_time = now if now is not None else datetime.now(UTC)
    promote_capped_jobs(db, daily_cap=daily_cap, now=current_time)
    job = claim_next_pending_job(db, now=current_time)
    if job is None:
        return False

    key_kind: KeyKind = "assistant"
    key_max_trust: TrustLevel = "low"
    if job.key_id is not None:
        key_row = db.get(ApiKey, job.key_id)
        if key_row is not None and key_row.revoked_at is None:
            key_kind = cast(KeyKind, key_row.kind)
            key_max_trust = cast(TrustLevel, key_row.max_trust)

    try:
        result = process_raw_input_extraction(
            db,
            raw_input=job,
            provider=provider,
            key_kind=key_kind,
            key_max_trust=key_max_trust,
        )
        refreshed = db.get(RawInput, job.id)
        if refreshed is not None:
            refreshed.status = "completed"
            refreshed.processed_at = current_time
            refreshed.last_error = None
            refreshed.extraction_counts = result.counts.model_dump()
            db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        error_name = type(exc).__name__
        logger.warning("Async ingest job failed job_id=%s error=%s", job.id, error_name)
        refreshed = db.get(RawInput, job.id)
        if refreshed is not None:
            schedule_raw_input_retry(
                db,
                raw_input=refreshed,
                error_name=error_name,
                now=current_time,
            )
    return True


def run_worker_drain(
    db: Session,
    *,
    provider: LLMProvider,
    daily_cap: int = 0,
    max_jobs: int = 100,
    now: datetime | None = None,
) -> int:
    """Process up to max_jobs pending jobs synchronously and return count processed."""
    processed = 0
    while processed < max_jobs and process_next_job(
        db,
        provider=provider,
        daily_cap=daily_cap,
        now=now,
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
    ) -> None:
        self._session_factory = session_factory
        self._provider = provider
        self._daily_cap = daily_cap
        self._poll_seconds = poll_seconds
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the background worker thread."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="cairn-ingest-worker", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Signal the worker thread to stop and wait briefly for clean exit."""
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            did_work = False
            db = self._session_factory()
            try:
                did_work = process_next_job(
                    db,
                    provider=self._provider,
                    daily_cap=self._daily_cap,
                )
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                logger.warning("Worker poll cycle failed error=%s", type(exc).__name__)
            finally:
                db.close()

            if not did_work:
                self._stop_event.wait(self._poll_seconds)
