"""Memory ingestion, chunking, evidence check, locking, and supersession pipeline."""

import hashlib
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.auth.keys import Principal
from app.config import get_settings
from app.errors import InvalidRequestError, TooLargeError
from app.memory.policy import (
    SINGLE_VALUED_ATTRIBUTES,
    SOURCE_TRUST,
    TRUST_ORDER,
    ClientSource,
    KeyKind,
    OriginType,
    SourceType,
    TrustLevel,
    compute_effective_trust,
    decide_initial_status,
    decide_self_chat_initial_status,
    has_grounded_evidence,
    is_instruction_like,
    resolve_ingest_source,
)
from app.memory.schemas import (
    CONTAINER_TAG_RE,
    MAX_CHUNK_CHARS,
    MAX_CONTENT_CHARS,
    MAX_FACT_CHARS,
    MAX_FACTS_PER_ADD,
    MAX_JUDGE_CALLS_PER_ADD,
    AddCounts,
    AddMemoryResult,
    CreatedMemoryItem,
    IngestJobAcceptedResult,
)
from app.models import (
    CLIENT_SOURCES,
    ORIGIN_TYPES,
    Memory,
    MemoryEvent,
    RawInput,
)
from app.providers.base import (
    ExtractedFact,
    ExtractionFailedError,
    FactAttribute,
    FactKind,
    LLMProvider,
)

SUPERSESSION_DISTANCE_TOLERANCE = 1e-6
SUPERSESSION_CANDIDATE_LIMIT = 5
_BLANK_LINE_SPLIT_RE = re.compile(r"\r?\n\s*\r?\n")


class JobLockLostError(RuntimeError):
    """Raised when a worker loses ownership of a RawInput lock before committing."""


def _pack_units(units: list[str], separator: str, max_chunk_chars: int) -> list[str]:
    """Greedily join non-empty units with separator without exceeding max_chunk_chars."""
    packed: list[str] = []
    current = ""
    for unit in units:
        if not unit:
            continue
        if not current:
            current = unit
            continue
        candidate_len = len(current) + len(separator) + len(unit)
        if candidate_len <= max_chunk_chars:
            current = f"{current}{separator}{unit}"
        else:
            packed.append(current)
            current = unit
    if current:
        packed.append(current)
    return packed


def _split_long_line(line: str, max_chunk_chars: int) -> list[str]:
    """Split a single oversized line on whitespace and, if needed, hard character slices."""
    words = line.split()
    pieces: list[str] = []
    for word in words:
        if len(word) <= max_chunk_chars:
            pieces.append(word)
        else:
            for start in range(0, len(word), max_chunk_chars):
                pieces.append(word[start : start + max_chunk_chars])
    return _pack_units(pieces, " ", max_chunk_chars)


def _split_oversized_paragraph(paragraph: str, max_chunk_chars: int) -> list[str]:
    """Split a paragraph exceeding max_chunk_chars on newlines, whitespace, and char slices."""
    line_units: list[str] = []
    for raw_line in paragraph.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if len(line) <= max_chunk_chars:
            line_units.append(line)
        else:
            line_units.extend(_split_long_line(line, max_chunk_chars))
    return _pack_units(line_units, "\n", max_chunk_chars)


def chunk_content(content: str, max_chunk_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    """Split content on blank lines and pack into 1..max_chunk_chars character chunks."""
    if max_chunk_chars <= 0:
        raise ValueError("max_chunk_chars must be positive.")

    stripped = content.strip()
    if not stripped:
        return []

    units: list[str] = []
    for raw_paragraph in _BLANK_LINE_SPLIT_RE.split(stripped):
        paragraph = raw_paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph) <= max_chunk_chars:
            units.append(paragraph)
        else:
            units.extend(_split_oversized_paragraph(paragraph, max_chunk_chars))

    return _pack_units(units, "\n\n", max_chunk_chars)


def _advisory_lock_key(user_id: uuid.UUID, container_tag: str) -> int:
    """Compute a deterministic signed 64-bit integer advisory lock key for (user, container)."""
    digest = hashlib.sha256(f"{user_id}:{container_tag}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def acquire_container_lock(db: Session, user_id: uuid.UUID, container_tag: str) -> None:
    """Acquire a PostgreSQL transaction-scoped advisory lock for (user_id, container_tag)."""
    lock_key = _advisory_lock_key(user_id, container_tag)
    db.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": lock_key})


def _has_quarantine_quota(
    db: Session,
    *,
    user_id: uuid.UUID,
    created_by_key_id: uuid.UUID | None,
) -> bool:
    """Return True if created_by_key_id is below MAX_QUARANTINED_PER_KEY, False when full."""
    if created_by_key_id is None:
        return True
    max_quarantined = get_settings().MAX_QUARANTINED_PER_KEY
    current_count = db.execute(
        select(func.count(Memory.id)).where(
            Memory.user_id == user_id,
            Memory.created_by_key_id == created_by_key_id,
            Memory.status == "quarantined",
        )
    ).scalar_one()
    return int(current_count) < max_quarantined


def find_supersession_candidates(
    db: Session,
    user_id: uuid.UUID,
    container_tag: str,
    embedding: list[float],
    *,
    subject: str = "user",
    attribute: FactAttribute = "other",
    exclude_memory_id: uuid.UUID | None = None,
    similarity_threshold: float | None = None,
) -> list[Memory]:
    """Rule S1, T11 & 6.3: Attribute-first candidates with cosine similarity fallback."""
    candidates: list[Memory] = []
    seen_ids: set[uuid.UUID] = set()

    if attribute != "other":
        attr_stmt = (
            select(Memory)
            .where(
                Memory.user_id == user_id,
                Memory.container_tag == container_tag,
                Memory.status == "active",
                Memory.subject == subject,
                Memory.attribute == attribute,
            )
            .order_by(Memory.updated_at.desc(), Memory.id.desc())
            .limit(SUPERSESSION_CANDIDATE_LIMIT)
        )
        if exclude_memory_id is not None:
            attr_stmt = attr_stmt.where(Memory.id != exclude_memory_id)
        for row in db.execute(attr_stmt).scalars().all():
            candidates.append(row)
            seen_ids.add(row.id)

    if len(candidates) >= SUPERSESSION_CANDIDATE_LIMIT:
        return candidates[:SUPERSESSION_CANDIDATE_LIMIT]

    threshold = (
        similarity_threshold
        if similarity_threshold is not None
        else get_settings().S1_SIMILARITY_THRESHOLD
    )
    max_cosine_distance = max(0.0, (1.0 - threshold) + SUPERSESSION_DISTANCE_TOLERANCE)
    distance = Memory.embedding.cosine_distance(embedding)
    vec_stmt = (
        select(Memory)
        .where(
            Memory.user_id == user_id,
            Memory.container_tag == container_tag,
            Memory.status == "active",
            distance <= max_cosine_distance,
        )
        .order_by(distance.asc())
        .limit(SUPERSESSION_CANDIDATE_LIMIT)
    )
    if exclude_memory_id is not None:
        vec_stmt = vec_stmt.where(Memory.id != exclude_memory_id)
    for row in db.execute(vec_stmt).scalars().all():
        if row.id not in seen_ids:
            candidates.append(row)
            seen_ids.add(row.id)
        if len(candidates) >= SUPERSESSION_CANDIDATE_LIMIT:
            break
    return candidates


def _persist_quarantined_memory(
    db: Session,
    *,
    user_id: uuid.UUID,
    container_tag: str,
    fact: str,
    kind: FactKind,
    attribute: FactAttribute,
    subject: str,
    confidence: float,
    sensitive: bool,
    embedding: list[float],
    source: SourceType,
    client_source: ClientSource,
    conversation_id: str | None,
    message_id: str | None,
    declared_trust: TrustLevel,
    effective_trust: TrustLevel,
    is_instruction: bool,
    actor: str,
    reason: str,
    raw_input_id: uuid.UUID | None,
    created_by_key_id: uuid.UUID | None,
    tainted_by_chunk: bool = False,
    conflicting_memory_ids: list[str] | None = None,
) -> Memory | None:
    """Persist a quarantined memory row and audit event if key quarantine quota allows."""
    if not _has_quarantine_quota(
        db,
        user_id=user_id,
        created_by_key_id=created_by_key_id,
    ):
        return None
    quarantined_mem = Memory(
        user_id=user_id,
        container_tag=container_tag,
        fact=fact,
        kind=kind,
        attribute=attribute,
        subject=subject,
        confidence=confidence,
        sensitive=sensitive,
        embedding=embedding,
        source=source,
        client_source=client_source,
        conversation_id=conversation_id,
        message_id=message_id,
        declared_trust=declared_trust,
        effective_trust=effective_trust,
        is_instruction=is_instruction,
        status="quarantined",
        raw_input_id=raw_input_id,
        created_by_key_id=created_by_key_id,
    )
    db.add(quarantined_mem)
    db.flush()
    detail: dict[str, object] = {
        "reason": reason,
        "source": source,
        "client_source": client_source,
        "declared_trust": declared_trust,
        "effective_trust": effective_trust,
        "is_instruction": is_instruction,
        "sensitive": sensitive,
    }
    if tainted_by_chunk:
        detail["tainted_by_chunk"] = True
    if conflicting_memory_ids:
        detail["conflicting_memory_ids"] = conflicting_memory_ids
    db.add(
        MemoryEvent(
            user_id=user_id,
            memory_id=quarantined_mem.id,
            event="quarantined",
            actor=actor,
            detail=detail,
        )
    )
    db.flush()
    return quarantined_mem


def resolve_and_store_active_fact(
    db: Session,
    *,
    provider: LLMProvider,
    user_id: uuid.UUID,
    container_tag: str,
    fact: str,
    kind: FactKind,
    embedding: list[float],
    source: SourceType,
    declared_trust: TrustLevel,
    effective_trust: TrustLevel,
    is_instruction: bool,
    actor: str,
    attribute: FactAttribute = "other",
    subject: str = "user",
    confidence: float = 1.0,
    sensitive: bool = False,
    client_source: ClientSource = "other",
    conversation_id: str | None = None,
    message_id: str | None = None,
    raw_input_id: uuid.UUID | None = None,
    created_by_key_id: uuid.UUID | None = None,
    respect_trust_comparison: bool = True,
    quarantine_on_conflict: bool = False,
    exclude_memory_id: uuid.UUID | None = None,
    existing_memory: Memory | None = None,
    tainted_by_chunk: bool = False,
    judge_budget: list[int] | None = None,
    stats: dict[str, int] | None = None,
) -> tuple[Memory | None, Literal["active", "quarantined", "duplicate", "quarantine_dropped"]]:
    """Run S1-S3 & 6.3 supersession/dedup for an eligible-active fact and persist rows/events."""
    candidates = find_supersession_candidates(
        db,
        user_id=user_id,
        container_tag=container_tag,
        embedding=embedding,
        subject=subject,
        attribute=attribute,
        exclude_memory_id=exclude_memory_id,
    )

    duplicate_candidate: Memory | None = None
    contradicting_candidates: list[Memory] = []
    skipped_judging = False
    for candidate in candidates:
        if judge_budget is not None and judge_budget[0] <= 0:
            skipped_judging = True
            break
        if judge_budget is not None:
            judge_budget[0] -= 1
        verdict = provider.judge(fact, candidate.fact)
        if verdict == "duplicate":
            duplicate_candidate = candidate
            break
        same_single_valued_attr = (
            attribute in SINGLE_VALUED_ATTRIBUTES
            and candidate.subject == subject
            and candidate.attribute == attribute
        )
        if verdict == "contradicts" or same_single_valued_attr:
            contradicting_candidates.append(candidate)

    now = datetime.now(UTC)

    # S2 & T6: Duplicate takes precedence; corroborate closest active match without raising trust.
    if duplicate_candidate is not None:
        duplicate_candidate.corroboration_count += 1
        duplicate_candidate.updated_at = now
        corrob_detail: dict[str, object] = {
            "source": source,
            "effective_trust": effective_trust,
        }
        if tainted_by_chunk:
            corrob_detail["tainted_by_chunk"] = True
        db.add(
            MemoryEvent(
                user_id=user_id,
                memory_id=duplicate_candidate.id,
                event="corroborated",
                actor=actor,
                detail=corrob_detail,
            )
        )
        if existing_memory is not None:
            existing_memory.status = "superseded"
            existing_memory.superseded_by = duplicate_candidate.id
            existing_memory.approved_at = now
            existing_memory.approved_by_user = True
            existing_memory.updated_at = now
            db.add(
                MemoryEvent(
                    user_id=user_id,
                    memory_id=existing_memory.id,
                    event="approved",
                    actor=actor,
                    detail={
                        "outcome": "duplicate",
                        "superseded_by": str(duplicate_candidate.id),
                    },
                )
            )
        db.flush()
        return None, "duplicate"

    # Fail closed if S1 candidates existed but judge budget ran out before full judgement.
    if skipped_judging:
        if stats is not None:
            stats["judge_skipped"] = stats.get("judge_skipped", 0) + 1
        if existing_memory is not None:
            return existing_memory, "quarantined"
        skipped_mem = _persist_quarantined_memory(
            db,
            user_id=user_id,
            container_tag=container_tag,
            fact=fact,
            kind=kind,
            attribute=attribute,
            subject=subject,
            confidence=confidence,
            sensitive=sensitive,
            embedding=embedding,
            source=source,
            client_source=client_source,
            conversation_id=conversation_id,
            message_id=message_id,
            declared_trust=declared_trust,
            effective_trust=effective_trust,
            is_instruction=is_instruction,
            actor=actor,
            reason="judge_skipped",
            raw_input_id=raw_input_id,
            created_by_key_id=created_by_key_id,
            tainted_by_chunk=tainted_by_chunk,
        )
        if skipped_mem is None:
            return None, "quarantine_dropped"
        return skipped_mem, "quarantined"

    # S3 & 7.2: Contradictions quarantine for self_chat conflicts or lower-trust new facts;
    # otherwise supersede conflicting active memories atomically.
    if contradicting_candidates:
        has_higher_trust_existing = any(
            TRUST_ORDER[cast(TrustLevel, cand.effective_trust)] > TRUST_ORDER[effective_trust]
            for cand in contradicting_candidates
        )
        if quarantine_on_conflict or (respect_trust_comparison and has_higher_trust_existing):
            conflict_reason = (
                "self_chat_attribute_conflict"
                if quarantine_on_conflict
                else "lower_trust_contradiction"
            )
            quarantined_mem = _persist_quarantined_memory(
                db,
                user_id=user_id,
                container_tag=container_tag,
                fact=fact,
                kind=kind,
                attribute=attribute,
                subject=subject,
                confidence=confidence,
                sensitive=sensitive,
                embedding=embedding,
                source=source,
                client_source=client_source,
                conversation_id=conversation_id,
                message_id=message_id,
                declared_trust=declared_trust,
                effective_trust=effective_trust,
                is_instruction=is_instruction,
                actor=actor,
                reason=conflict_reason,
                raw_input_id=raw_input_id,
                created_by_key_id=created_by_key_id,
                tainted_by_chunk=tainted_by_chunk,
                conflicting_memory_ids=[str(cand.id) for cand in contradicting_candidates],
            )
            if quarantined_mem is None:
                return None, "quarantine_dropped"
            return quarantined_mem, "quarantined"

        if existing_memory is not None:
            active_mem = existing_memory
            active_mem.status = "active"
            active_mem.approved_at = now
            active_mem.approved_by_user = True
            active_mem.updated_at = now
        else:
            active_mem = Memory(
                user_id=user_id,
                container_tag=container_tag,
                fact=fact,
                kind=kind,
                attribute=attribute,
                subject=subject,
                confidence=confidence,
                sensitive=sensitive,
                embedding=embedding,
                source=source,
                client_source=client_source,
                conversation_id=conversation_id,
                message_id=message_id,
                declared_trust=declared_trust,
                effective_trust=effective_trust,
                is_instruction=is_instruction,
                status="active",
                raw_input_id=raw_input_id,
                created_by_key_id=created_by_key_id,
            )
            db.add(active_mem)
            db.flush()

        for cand in contradicting_candidates:
            cand.status = "superseded"
            cand.superseded_by = active_mem.id
            cand.updated_at = now
            db.add(
                MemoryEvent(
                    user_id=user_id,
                    memory_id=cand.id,
                    event="superseded",
                    actor=actor,
                    detail={"superseded_by": str(active_mem.id)},
                )
            )

        created_conflict_detail: dict[str, object] = {
            "source": source,
            "client_source": client_source,
            "declared_trust": declared_trust,
            "effective_trust": effective_trust,
            "is_instruction": is_instruction,
            "superseded_count": len(contradicting_candidates),
        }
        if tainted_by_chunk:
            created_conflict_detail["tainted_by_chunk"] = True
        db.add(
            MemoryEvent(
                user_id=user_id,
                memory_id=active_mem.id,
                event="approved" if existing_memory is not None else "created",
                actor=actor,
                detail=created_conflict_detail,
            )
        )
        db.flush()
        return active_mem, "active"

    # Unrelated or no candidates: promote existing approved memory or insert active memory.
    if existing_memory is not None:
        new_mem = existing_memory
        new_mem.status = "active"
        new_mem.approved_at = now
        new_mem.approved_by_user = True
        new_mem.updated_at = now
    else:
        new_mem = Memory(
            user_id=user_id,
            container_tag=container_tag,
            fact=fact,
            kind=kind,
            attribute=attribute,
            subject=subject,
            confidence=confidence,
            sensitive=sensitive,
            embedding=embedding,
            source=source,
            client_source=client_source,
            conversation_id=conversation_id,
            message_id=message_id,
            declared_trust=declared_trust,
            effective_trust=effective_trust,
            is_instruction=is_instruction,
            status="active",
            raw_input_id=raw_input_id,
            created_by_key_id=created_by_key_id,
        )
        db.add(new_mem)
        db.flush()
    created_detail: dict[str, object] = {
        "source": source,
        "client_source": client_source,
        "declared_trust": declared_trust,
        "effective_trust": effective_trust,
        "is_instruction": is_instruction,
        "superseded_count": 0,
    }
    if tainted_by_chunk:
        created_detail["tainted_by_chunk"] = True
    db.add(
        MemoryEvent(
            user_id=user_id,
            memory_id=new_mem.id,
            event="approved" if existing_memory is not None else "created",
            actor=actor,
            detail=created_detail,
        )
    )
    db.flush()
    return new_mem, "active"


def _validate_ingest_inputs(content: str, container_tag: str, source: str) -> None:
    """Validate content, container_tag, and source before persisting raw_inputs."""
    if not content or not content.strip():
        raise InvalidRequestError("content must not be empty or whitespace only.")
    if len(content) > MAX_CONTENT_CHARS:
        raise TooLargeError(
            f"Message exceeds maximum length of {MAX_CONTENT_CHARS} characters. "
            "Please paste less text at once."
        )
    if CONTAINER_TAG_RE.fullmatch(container_tag) is None:
        raise InvalidRequestError("Invalid container_tag.")
    if source not in SOURCE_TRUST:
        raise InvalidRequestError("Invalid source.")


def _validate_async_ingest_fields(
    *,
    text_value: str,
    origin: str,
    client_source: str,
    container_tag: str,
) -> None:
    """Validate async ingest payload fields before enqueuing raw_inputs."""
    if not text_value or not text_value.strip():
        raise InvalidRequestError("text must not be empty or whitespace only.")
    if len(text_value) > MAX_CONTENT_CHARS:
        raise TooLargeError(
            f"Message exceeds maximum length of {MAX_CONTENT_CHARS} characters. "
            "Please paste less text at once."
        )
    if CONTAINER_TAG_RE.fullmatch(container_tag) is None:
        raise InvalidRequestError("Invalid container_tag.")
    if origin not in ORIGIN_TYPES:
        raise InvalidRequestError("Invalid origin.")
    if client_source not in CLIENT_SOURCES:
        raise InvalidRequestError("Invalid client source.")


def _resolve_source_key(
    *,
    source_key: str | None,
    conversation_id: str | None,
    message_id: str | None,
) -> str | None:
    """Resolve deterministic idempotency source_key from explicit key or conversation+message."""
    if source_key and source_key.strip():
        return source_key.strip()
    if conversation_id and conversation_id.strip() and message_id and message_id.strip():
        return f"{conversation_id.strip()}:{message_id.strip()}"
    return None


def _is_key_over_daily_cap(
    db: Session,
    *,
    key_id: uuid.UUID,
    now: datetime,
) -> bool:
    """Return True if key_id has reached EXTRACTION_DAILY_CAP_PER_KEY in the current UTC day."""
    cap = get_settings().EXTRACTION_DAILY_CAP_PER_KEY
    if cap <= 0:
        return False
    day_start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    used_today = db.execute(
        select(func.count(RawInput.id)).where(
            RawInput.key_id == key_id,
            RawInput.created_at >= day_start,
            RawInput.status != "pending_extraction",
        )
    ).scalar_one()
    return int(used_today) >= cap


def enqueue_ingest_job(
    db: Session,
    *,
    principal: Principal,
    text_value: str,
    origin: OriginType = "typed_by_user",
    client_source: ClientSource = "other",
    conversation_id: str | None = None,
    message_id: str | None = None,
    source_key: str | None = None,
    container_tag: str = "default",
    explicit_intent: bool = False,
    now: datetime | None = None,
) -> IngestJobAcceptedResult:
    """Validate, enforce idempotency & daily cap, persist pending raw_inputs row, and return 202."""
    _validate_async_ingest_fields(
        text_value=text_value,
        origin=origin,
        client_source=client_source,
        container_tag=container_tag,
    )

    resolved_source_key = _resolve_source_key(
        source_key=source_key,
        conversation_id=conversation_id,
        message_id=message_id,
    )
    resolved_source = resolve_ingest_source(principal.key_kind, origin)
    current_time = now if now is not None else datetime.now(UTC)
    over_cap = _is_key_over_daily_cap(db, key_id=principal.key_id, now=current_time)
    initial_job_status = "pending_extraction" if over_cap else "pending"

    if resolved_source_key is not None:
        insert_stmt = (
            pg_insert(RawInput)
            .values(
                user_id=principal.user_id,
                container_tag=container_tag,
                content=text_value,
                declared_source=resolved_source,
                origin=origin,
                client_source=client_source,
                conversation_id=conversation_id.strip() if conversation_id else None,
                message_id=message_id.strip() if message_id else None,
                source_key=resolved_source_key,
                explicit_intent=explicit_intent,
                status=initial_job_status,
                attempts=0,
                next_attempt_at=current_time,
                created_at=current_time,
                key_id=principal.key_id,
            )
            .on_conflict_do_nothing(
                index_elements=["key_id", "source_key"],
                index_where=text("key_id IS NOT NULL AND source_key IS NOT NULL"),
            )
            .returning(RawInput.id, RawInput.status)
        )
        inserted = db.execute(insert_stmt).first()
        if inserted is not None:
            db.commit()
            return IngestJobAcceptedResult(
                job_id=inserted[0],
                status=str(inserted[1]),
                deduplicated=False,
            )

        existing = db.execute(
            select(RawInput).where(
                RawInput.key_id == principal.key_id,
                RawInput.source_key == resolved_source_key,
            )
        ).scalar_one()
        db.commit()
        return IngestJobAcceptedResult(
            job_id=existing.id,
            status=existing.status,
            deduplicated=True,
        )

    raw_row = RawInput(
        user_id=principal.user_id,
        container_tag=container_tag,
        content=text_value,
        declared_source=resolved_source,
        origin=origin,
        client_source=client_source,
        conversation_id=conversation_id.strip() if conversation_id else None,
        message_id=message_id.strip() if message_id else None,
        source_key=None,
        explicit_intent=explicit_intent,
        status=initial_job_status,
        attempts=0,
        next_attempt_at=current_time,
        created_at=current_time,
        key_id=principal.key_id,
    )
    db.add(raw_row)
    db.commit()
    db.refresh(raw_row)
    return IngestJobAcceptedResult(
        job_id=raw_row.id,
        status=raw_row.status,
        deduplicated=False,
    )


def _extract_facts_from_content(
    *,
    content: str,
    provider: LLMProvider,
    origin: OriginType = "typed_by_user",
    source: SourceType | None = None,
) -> tuple[list[tuple[ExtractedFact, bool]], int, int, bool]:
    """Chunk content, extract facts, run Section 6.2 evidence check, and enforce fact caps."""
    chunks = chunk_content(content, max_chunk_chars=MAX_CHUNK_CHARS)
    kept_facts: list[tuple[ExtractedFact, bool]] = []
    dropped = 0
    ungrounded_dropped = 0
    truncated = False

    for chunk_idx, chunk in enumerate(chunks):
        if len(kept_facts) >= MAX_FACTS_PER_ADD:
            truncated = True
            break
        chunk_tainted = is_instruction_like(
            chunk,
            extractor_flag=False,
            origin=origin,
            source=source,
        )
        extracted = provider.extract(chunk)
        for item in extracted:
            if len(kept_facts) >= MAX_FACTS_PER_ADD:
                truncated = True
                break
            fact_text = item.fact.strip()
            if not fact_text or len(fact_text) > MAX_FACT_CHARS:
                dropped += 1
                continue
            if item.evidence is not None and not has_grounded_evidence(item.evidence, content):
                ungrounded_dropped += 1
                continue
            kept_facts.append(
                (
                    ExtractedFact(
                        fact=fact_text,
                        kind=item.kind,
                        is_instruction=item.is_instruction or chunk_tainted,
                        attribute=item.attribute,
                        subject=item.subject,
                        confidence=item.confidence,
                        sensitive=item.sensitive,
                        evidence=item.evidence,
                    ),
                    chunk_tainted,
                )
            )
        if truncated:
            break
        if len(kept_facts) >= MAX_FACTS_PER_ADD and chunk_idx < len(chunks) - 1:
            truncated = True
            break

    return kept_facts, dropped, ungrounded_dropped, truncated


def process_raw_input_extraction(
    db: Session,
    *,
    raw_input: RawInput,
    provider: LLMProvider,
    key_kind: KeyKind,
    key_max_trust: TrustLevel,
    expected_worker_id: str | None = None,
) -> AddMemoryResult:
    """Run extraction, evidence gating, embeddings, and T1-T6/S1-S3 for a persisted RawInput."""
    source = cast(SourceType, raw_input.declared_source)
    origin = cast(OriginType, raw_input.origin)
    client_source = cast(ClientSource, raw_input.client_source)
    declared_trust = SOURCE_TRUST[source]
    effective_trust = compute_effective_trust(source, key_max_trust)
    actor = (
        f"key:{raw_input.key_id}" if raw_input.key_id is not None else f"user:{raw_input.user_id}"
    )

    kept_facts, dropped, ungrounded_dropped, truncated = _extract_facts_from_content(
        content=raw_input.content,
        provider=provider,
        origin=origin,
        source=source,
    )

    if not kept_facts:
        return AddMemoryResult(
            raw_input_id=raw_input.id,
            memories=[],
            counts=AddCounts(dropped=dropped, ungrounded_dropped=ungrounded_dropped),
            truncated=truncated,
        )

    embeddings = provider.embed(
        [item.fact for item, _tainted in kept_facts],
        task="search_document",
    )
    if len(embeddings) != len(kept_facts):
        raise ExtractionFailedError("Embedding count did not match extracted fact count.")

    counts = AddCounts(dropped=dropped, ungrounded_dropped=ungrounded_dropped)
    created_memories: list[Memory] = []
    judge_budget = [MAX_JUDGE_CALLS_PER_ADD]
    judge_stats: dict[str, int] = {"judge_skipped": 0}

    try:
        db.execute(text("SET LOCAL lock_timeout = '5s'"))
        db.execute(text("SET LOCAL idle_in_transaction_session_timeout = '60s'"))
        acquire_container_lock(db, raw_input.user_id, raw_input.container_tag)
        if expected_worker_id is not None:
            lock_row = db.execute(
                select(RawInput.status, RawInput.locked_by)
                .where(RawInput.id == raw_input.id)
                .with_for_update()
            ).one_or_none()
            if lock_row is None or lock_row[0] != "processing" or lock_row[1] != expected_worker_id:
                raise JobLockLostError("RawInput worker lock lost before persisting memories.")

        for (fact_item, tainted_by_chunk), embedding in zip(kept_facts, embeddings, strict=True):
            is_instruction = is_instruction_like(
                fact_item.fact,
                extractor_flag=fact_item.is_instruction or tainted_by_chunk,
                origin=origin,
                source=source,
            )

            # Section 6.2 & 7.3: self_chat facts require verified evidence to auto-activate.
            if (
                (key_kind == "self_chat" or source == "self_chat")
                and fact_item.evidence is None
                and not has_grounded_evidence(fact_item.fact, raw_input.content)
            ):
                counts.ungrounded_dropped += 1
                continue

            is_self_chat_path = key_kind == "self_chat" or source == "self_chat"
            quarantine_reason: str | None = None
            if is_self_chat_path:
                initial_status, quarantine_reason = decide_self_chat_initial_status(
                    effective_trust=effective_trust,
                    origin=origin,
                    is_instruction=is_instruction,
                    sensitive=fact_item.sensitive,
                    confidence=fact_item.confidence,
                    explicit_intent=raw_input.explicit_intent,
                    has_attribute_conflict=False,
                    client_source=client_source,
                )
            else:
                initial_status = decide_initial_status(
                    effective_trust,
                    is_instruction,
                    sensitive=fact_item.sensitive,
                )
                if initial_status == "quarantined":
                    if fact_item.sensitive:
                        quarantine_reason = "sensitive_fact"
                    elif effective_trust == "low":
                        quarantine_reason = "low_effective_trust"
                    else:
                        quarantine_reason = "instruction_requires_high_trust"

            if initial_status == "quarantined":
                # T5: Quarantined facts skip S1-S3 completely.
                q_mem = _persist_quarantined_memory(
                    db,
                    user_id=raw_input.user_id,
                    container_tag=raw_input.container_tag,
                    fact=fact_item.fact,
                    kind=fact_item.kind,
                    attribute=fact_item.attribute,
                    subject=fact_item.subject,
                    confidence=fact_item.confidence,
                    sensitive=fact_item.sensitive,
                    embedding=embedding,
                    source=source,
                    client_source=client_source,
                    conversation_id=raw_input.conversation_id,
                    message_id=raw_input.message_id,
                    declared_trust=declared_trust,
                    effective_trust=effective_trust,
                    is_instruction=is_instruction,
                    actor=actor,
                    reason=quarantine_reason or "quarantined",
                    raw_input_id=raw_input.id,
                    created_by_key_id=raw_input.key_id,
                    tainted_by_chunk=tainted_by_chunk,
                )
                if q_mem is None:
                    counts.quarantine_dropped += 1
                else:
                    counts.quarantined += 1
                    created_memories.append(q_mem)
                continue

            stored_mem, outcome = resolve_and_store_active_fact(
                db,
                provider=provider,
                user_id=raw_input.user_id,
                container_tag=raw_input.container_tag,
                fact=fact_item.fact,
                kind=fact_item.kind,
                attribute=fact_item.attribute,
                subject=fact_item.subject,
                confidence=fact_item.confidence,
                sensitive=fact_item.sensitive,
                embedding=embedding,
                source=source,
                client_source=client_source,
                conversation_id=raw_input.conversation_id,
                message_id=raw_input.message_id,
                declared_trust=declared_trust,
                effective_trust=effective_trust,
                is_instruction=is_instruction,
                actor=actor,
                raw_input_id=raw_input.id,
                created_by_key_id=raw_input.key_id,
                respect_trust_comparison=True,
                quarantine_on_conflict=is_self_chat_path,
                tainted_by_chunk=tainted_by_chunk,
                judge_budget=judge_budget,
                stats=judge_stats,
            )
            if outcome == "duplicate":
                counts.duplicates += 1
            elif outcome == "quarantine_dropped":
                counts.quarantine_dropped += 1
            elif outcome == "quarantined":
                counts.quarantined += 1
                if stored_mem is not None:
                    created_memories.append(stored_mem)
            else:
                counts.active += 1
                if stored_mem is not None:
                    created_memories.append(stored_mem)

        counts.judge_skipped = judge_stats["judge_skipped"]
        result_items = [CreatedMemoryItem.model_validate(mem) for mem in created_memories]
        db.commit()
    except Exception:
        db.rollback()
        raise

    return AddMemoryResult(
        raw_input_id=raw_input.id,
        memories=result_items,
        counts=counts,
        truncated=truncated,
    )


def ingest_memories(
    db: Session,
    *,
    principal: Principal,
    provider: LLMProvider,
    content: str,
    source: SourceType,
    container_tag: str = "default",
    origin: OriginType = "typed_by_user",
    client_source: ClientSource = "other",
    conversation_id: str | None = None,
    message_id: str | None = None,
    explicit_intent: bool = False,
) -> AddMemoryResult:
    """Validate, persist raw_inputs, extract/embed facts synchronously, and run T1-T6 & S1-S3."""
    _validate_ingest_inputs(content, container_tag, source)

    # Persist and commit raw_inputs before any provider calls so provider errors keep the raw row.
    raw_input = RawInput(
        user_id=principal.user_id,
        container_tag=container_tag,
        content=content,
        declared_source=source,
        origin=origin,
        client_source=client_source,
        conversation_id=conversation_id,
        message_id=message_id,
        explicit_intent=explicit_intent,
        status="completed",
        processed_at=datetime.now(UTC),
        key_id=principal.key_id,
    )
    db.add(raw_input)
    db.flush()
    db.commit()

    return process_raw_input_extraction(
        db,
        raw_input=raw_input,
        provider=provider,
        key_kind=principal.key_kind,
        key_max_trust=principal.max_trust,
    )


def compute_retry_delay_seconds(attempts: int) -> int:
    """Compute bounded exponential backoff in seconds for failed async extraction jobs."""
    delay = 5 * (2 ** max(0, attempts - 1))
    return int(min(300, delay))


def schedule_raw_input_retry(
    db: Session,
    *,
    raw_input: RawInput,
    error_name: str,
    max_attempts: int = 5,
    now: datetime | None = None,
) -> str:
    """Record sanitized error class name and either schedule retry or mark failed (6.4, T10)."""
    current_time = now if now is not None else datetime.now(UTC)
    sanitized_error = error_name[:64]
    raw_input.attempts += 1
    raw_input.last_error = sanitized_error
    raw_input.locked_at = None
    raw_input.locked_by = None
    if raw_input.attempts >= max_attempts:
        raw_input.status = "failed"
        raw_input.next_attempt_at = None
        db.add(
            MemoryEvent(
                user_id=raw_input.user_id,
                memory_id=None,
                event="job_failed",
                actor="system:worker",
                detail={
                    "raw_input_id": str(raw_input.id),
                    "attempts": raw_input.attempts,
                    "error": sanitized_error,
                },
            )
        )
    else:
        raw_input.status = "pending"
        raw_input.next_attempt_at = current_time + timedelta(
            seconds=compute_retry_delay_seconds(raw_input.attempts)
        )
    db.commit()
    return raw_input.status
