"""High-level memory business-logic service called by API routes, MCP tools, and console."""

import base64
import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import CursorResult, delete, func, or_, select, text, update
from sqlalchemy.orm import Session

from app.auth.keys import Principal, create_api_key
from app.config import get_provider_health_names, get_settings
from app.errors import ForbiddenByTrustError, InvalidRequestError, NotFoundError
from app.memory.pipeline import (
    acquire_container_lock,
    enqueue_ingest_job,
    find_supersession_candidates,
    ingest_memories,
    resolve_and_store_active_fact,
)
from app.memory.policy import (
    TRUST_ORDER,
    ClientSource,
    KeyKind,
    MemoryStatus,
    OriginType,
    SourceType,
    TrustLevel,
    can_key_forget,
)
from app.memory.schemas import (
    CONTAINER_TAG_RE,
    DEFAULT_LIST_LIMIT,
    DEFAULT_SEARCH_LIMIT,
    MAX_FACT_CHARS,
    MAX_LIST_LIMIT,
    PROFILE_DYNAMIC_DAYS,
    PROFILE_ITEM_LIMIT,
    AddMemoryResult,
    IngestBatchAcceptedResult,
    IngestJobAcceptedResult,
    IngestJobStatusResult,
    IngestRequest,
    MemoryDetailResult,
    MemoryEventItem,
    MemoryListItem,
    MemoryListResult,
    ProfileMemoryItem,
    ProfileResult,
    SearchResult,
)
from app.memory.search import search_memories as _search_memories
from app.models import (
    FACT_ATTRIBUTES,
    KEY_KINDS,
    MEMORY_STATUSES,
    ApiKey,
    Memory,
    MemoryEvent,
    RawInput,
    User,
)
from app.providers.base import FactAttribute, FactKind, LLMProvider


def add_memories(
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
    """Ingest raw text for the authenticated principal and return created/quarantined items."""
    return ingest_memories(
        db,
        principal=principal,
        provider=provider,
        content=content,
        source=source,
        container_tag=container_tag,
        origin=origin,
        client_source=client_source,
        conversation_id=conversation_id,
        message_id=message_id,
        explicit_intent=explicit_intent,
    )


def enqueue_ingest(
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
    """Validate and enqueue an async extraction job for raw message text (Section 6.4, 6.5)."""
    return enqueue_ingest_job(
        db,
        principal=principal,
        text_value=text_value,
        origin=origin,
        client_source=client_source,
        conversation_id=conversation_id,
        message_id=message_id,
        source_key=source_key,
        container_tag=container_tag,
        explicit_intent=explicit_intent,
        now=now,
    )


def enqueue_ingest_batch(
    db: Session,
    *,
    principal: Principal,
    items: list[IngestRequest],
) -> IngestBatchAcceptedResult:
    """Enqueue up to 20 async extraction jobs in sequence for export backfill."""
    jobs = [
        enqueue_ingest_job(
            db,
            principal=principal,
            text_value=item.text,
            origin=item.origin,
            client_source=item.source,
            conversation_id=item.conversation_id,
            message_id=item.message_id,
            source_key=item.source_key,
            container_tag=item.container_tag,
            explicit_intent=item.explicit_intent,
        )
        for item in items
    ]
    return IngestBatchAcceptedResult(jobs=jobs)


def get_ingest_job_status(
    db: Session,
    *,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
) -> IngestJobStatusResult:
    """Return user-scoped async ingest job status without leaking raw or fact text (T10, T11)."""
    row = db.execute(
        select(RawInput).where(RawInput.id == job_id, RawInput.user_id == user_id)
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError("Ingest job not found.")
    return IngestJobStatusResult(
        job_id=row.id,
        status=row.status,
        attempts=row.attempts,
        last_error=row.last_error,
        created_at=row.created_at,
        processed_at=row.processed_at,
        counts=row.extraction_counts,
    )


def _load_user_memory(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
) -> Memory:
    """Load a memory scoped by user_id (Rule T11), raising 404 NotFoundError if absent."""
    memory = db.execute(
        select(Memory).where(Memory.id == memory_id, Memory.user_id == user_id)
    ).scalar_one_or_none()
    if memory is None:
        raise NotFoundError("Memory not found.")
    return memory


def _delete_memory_with_event(
    db: Session,
    memory: Memory,
    *,
    actor: str,
) -> None:
    """Record content-free event, delete memory, delete unreferenced raw_input, and commit."""
    user_id = memory.user_id
    raw_input_id = memory.raw_input_id
    db.add(
        MemoryEvent(
            user_id=user_id,
            memory_id=memory.id,
            event="forgotten",
            actor=actor,
            detail={
                "previous_status": memory.status,
                "effective_trust": memory.effective_trust,
            },
        )
    )
    db.flush()
    db.delete(memory)
    db.flush()
    if raw_input_id is not None:
        remaining = db.execute(
            select(func.count(Memory.id)).where(
                Memory.user_id == user_id,
                Memory.raw_input_id == raw_input_id,
            )
        ).scalar_one()
        if int(remaining) == 0:
            raw_row = db.execute(
                select(RawInput).where(
                    RawInput.id == raw_input_id,
                    RawInput.user_id == user_id,
                )
            ).scalar_one_or_none()
            if raw_row is not None:
                db.delete(raw_row)
    db.commit()


def forget_as_key(
    db: Session,
    *,
    principal: Principal,
    memory_id: uuid.UUID,
) -> None:
    """Hard-delete a user-owned memory for an API key, always enforcing T8 and T11."""
    memory = _load_user_memory(db, user_id=principal.user_id, memory_id=memory_id)
    if not can_key_forget(principal.max_trust, cast(TrustLevel, memory.effective_trust)):
        raise ForbiddenByTrustError("API key trust ceiling cannot forget this memory.")
    _delete_memory_with_event(db, memory, actor=f"key:{principal.key_id}")


def forget_as_console(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
) -> None:
    """Hard-delete any memory owned by the signed-in console user (T8, T11, S5)."""
    memory = _load_user_memory(db, user_id=user_id, memory_id=memory_id)
    _delete_memory_with_event(db, memory, actor=f"user:{user_id}")


def search_memories(
    db: Session,
    *,
    principal: Principal,
    provider: LLMProvider,
    q: str,
    container_tag: str = "default",
    limit: int = DEFAULT_SEARCH_LIMIT,
    include_unverified: bool = False,
    now: datetime | None = None,
) -> SearchResult:
    """Run hybrid memory search scoped to the authenticated principal's user_id (Rule T11)."""
    effective_include_unverified = (
        False if principal.key_kind == "assistant" else include_unverified
    )
    return _search_memories(
        db,
        provider=provider,
        user_id=principal.user_id,
        q=q,
        container_tag=container_tag,
        limit=limit,
        include_unverified=effective_include_unverified,
        now=now,
    )


def _to_profile_item(row: Memory) -> ProfileMemoryItem:
    """Map an active Memory ORM row to a ProfileMemoryItem schema."""
    return ProfileMemoryItem(
        id=row.id,
        fact=row.fact,
        kind=cast(FactKind, row.kind),
        attribute=cast(FactAttribute, row.attribute),
        source=cast(SourceType, row.source),
        client_source=cast(ClientSource, row.client_source),
        conversation_id=row.conversation_id,
        trust=cast(TrustLevel, row.effective_trust),
        status=cast(MemoryStatus, row.status),
        is_instruction=row.is_instruction,
        created_at=row.created_at,
    )


def get_profile(
    db: Session,
    *,
    user_id: uuid.UUID,
    container_tag: str = "default",
    now: datetime | None = None,
) -> ProfileResult:
    """Return user/container-scoped active stable and recent (30d) profile memories (T4, T11)."""
    if CONTAINER_TAG_RE.fullmatch(container_tag) is None:
        raise InvalidRequestError("Invalid container_tag.")

    if now is None:
        current_time = datetime.now(UTC)
    elif now.tzinfo is None:
        current_time = now.replace(tzinfo=UTC)
    else:
        current_time = now.astimezone(UTC)

    cutoff = current_time - timedelta(days=PROFILE_DYNAMIC_DAYS)
    base_filters = (
        Memory.user_id == user_id,
        Memory.container_tag == container_tag,
        Memory.status == "active",
    )
    static_kinds = ("stable", "fact", "preference", "decision", "project", "goal")
    static_stmt = (
        select(Memory)
        .where(*base_filters, Memory.kind.in_(static_kinds))
        .order_by(Memory.created_at.desc(), Memory.id.desc())
        .limit(PROFILE_ITEM_LIMIT)
    )
    dynamic_stmt = (
        select(Memory)
        .where(*base_filters, Memory.kind == "recent", Memory.created_at >= cutoff)
        .order_by(Memory.created_at.desc(), Memory.id.desc())
        .limit(PROFILE_ITEM_LIMIT)
    )
    static_rows = db.execute(static_stmt).scalars().all()
    dynamic_rows = db.execute(dynamic_stmt).scalars().all()
    return ProfileResult(
        static=[_to_profile_item(row) for row in static_rows],
        dynamic=[_to_profile_item(row) for row in dynamic_rows],
    )


def _to_memory_list_item(row: Memory) -> MemoryListItem:
    """Map a Memory ORM row to MemoryListItem with T9 trust/source/status/unverified fields."""
    return MemoryListItem(
        id=row.id,
        fact=row.fact,
        kind=cast(FactKind, row.kind),
        attribute=cast(FactAttribute, row.attribute),
        subject=row.subject,
        confidence=row.confidence,
        sensitive=row.sensitive,
        source=cast(SourceType, row.source),
        client_source=cast(ClientSource, row.client_source),
        conversation_id=row.conversation_id,
        trust=cast(TrustLevel, row.effective_trust),
        status=cast(MemoryStatus, row.status),
        unverified=(row.status == "quarantined"),
        is_instruction=row.is_instruction,
        corroboration_count=row.corroboration_count,
        superseded_by=row.superseded_by,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def encode_memory_cursor(created_at: datetime, memory_id: uuid.UUID) -> str:
    """Encode a keyset (created_at, id) pagination cursor as opaque URL-safe base64."""
    utc_dt = (
        created_at.replace(tzinfo=UTC) if created_at.tzinfo is None else created_at.astimezone(UTC)
    )
    payload = json.dumps(
        {"ts": utc_dt.isoformat(), "id": str(memory_id)},
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_memory_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    """Decode and validate an opaque keyset pagination cursor."""
    if not cursor or len(cursor) > 512:
        raise InvalidRequestError("Invalid pagination cursor.")
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise InvalidRequestError("Invalid pagination cursor.")
        raw_ts = parsed.get("ts")
        raw_id = parsed.get("id")
        if not isinstance(raw_ts, str) or not isinstance(raw_id, str):
            raise InvalidRequestError("Invalid pagination cursor.")
        ts = datetime.fromisoformat(raw_ts)
        utc_ts = ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)
        mem_id = uuid.UUID(raw_id)
    except InvalidRequestError:
        raise
    except (ValueError, UnicodeDecodeError):
        raise InvalidRequestError("Invalid pagination cursor.") from None
    return utc_ts, mem_id


def list_memories(
    db: Session,
    *,
    user_id: uuid.UUID,
    container_tag: str | None = "default",
    status: str = "active",
    limit: int = DEFAULT_LIST_LIMIT,
    cursor: str | None = None,
    key_kind: KeyKind | None = None,
) -> MemoryListResult:
    """Return user/container/status-scoped memories ordered newest-first with keyset cursor."""
    if container_tag is not None and CONTAINER_TAG_RE.fullmatch(container_tag) is None:
        raise InvalidRequestError("Invalid container_tag.")
    if status not in MEMORY_STATUSES:
        raise InvalidRequestError("Invalid memory status filter.")
    if key_kind == "assistant" and status in ("quarantined", "rejected"):
        raise ForbiddenByTrustError("Assistant keys cannot list quarantined or rejected memories.")
    if isinstance(limit, bool) or limit < 1 or limit > MAX_LIST_LIMIT:
        raise InvalidRequestError(f"limit must be between 1 and {MAX_LIST_LIMIT}.")

    stmt = select(Memory).where(
        Memory.user_id == user_id,
        Memory.status == status,
    )
    if container_tag is not None:
        stmt = stmt.where(Memory.container_tag == container_tag)
    if cursor is not None:
        cursor_ts, cursor_id = decode_memory_cursor(cursor)
        stmt = stmt.where(
            or_(
                Memory.created_at < cursor_ts,
                (Memory.created_at == cursor_ts) & (Memory.id < cursor_id),
            )
        )

    rows = list(
        db.execute(stmt.order_by(Memory.created_at.desc(), Memory.id.desc()).limit(limit + 1))
        .scalars()
        .all()
    )
    has_more = len(rows) > limit
    page_rows = rows[:limit]
    next_cursor = (
        encode_memory_cursor(page_rows[-1].created_at, page_rows[-1].id)
        if has_more and page_rows
        else None
    )
    return MemoryListResult(
        memories=[_to_memory_list_item(row) for row in page_rows],
        next_cursor=next_cursor,
    )


def get_memory_detail(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
    key_kind: KeyKind | None = None,
) -> MemoryDetailResult:
    """Return one user-owned memory and its chronological audit events (T10, T11)."""
    memory = _load_user_memory(db, user_id=user_id, memory_id=memory_id)
    if key_kind == "assistant" and memory.status != "active":
        raise ForbiddenByTrustError("Assistant keys can only access active memory details.")
    event_rows = list(
        db.execute(
            select(MemoryEvent)
            .where(MemoryEvent.user_id == user_id, MemoryEvent.memory_id == memory.id)
            .order_by(MemoryEvent.created_at.asc(), MemoryEvent.id.asc())
        )
        .scalars()
        .all()
    )
    return MemoryDetailResult(
        memory=_to_memory_list_item(memory),
        events=[MemoryEventItem.model_validate(evt) for evt in event_rows],
    )


@dataclass(frozen=True)
class ConsoleKeyView:
    """API key display row for the console paired with its quarantined memory count."""

    id: uuid.UUID
    name: str
    kind: KeyKind
    max_trust: TrustLevel
    key_prefix: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None
    quarantined_count: int


@dataclass(frozen=True)
class SimilarActiveMemoryView:
    """Read-only active memory shown on review queue as potential supersession target."""

    id: uuid.UUID
    fact: str
    source: SourceType
    trust: TrustLevel


REVIEW_QUEUE_PAGE_SIZE = 50


@dataclass(frozen=True)
class ReviewQueueItem:
    """Quarantined memory item rendered in the console review queue."""

    id: uuid.UUID
    fact: str
    container_tag: str
    kind: FactKind
    attribute: FactAttribute
    confidence: float
    sensitive: bool
    source: SourceType
    client_source: ClientSource
    conversation_id: str | None
    trust: TrustLevel
    is_instruction: bool
    created_at: datetime
    reason: str
    created_by_key_id: uuid.UUID | None
    created_by_key_name: str | None = None
    similar_active_facts: list[SimilarActiveMemoryView] = field(default_factory=list)


@dataclass(frozen=True)
class ReviewBatchGroup:
    """Quarantined items grouped by client source and conversation for batch review."""

    client_source: ClientSource
    conversation_id: str | None
    group_label: str
    total_count: int
    items: list[ReviewQueueItem]


@dataclass(frozen=True)
class SupersededHistoryEntry:
    """Prior superseded fact replaced by a currently active memory."""

    id: uuid.UUID
    fact: str
    superseded_at: datetime


@dataclass(frozen=True)
class ActivitySummary:
    """Console activity metrics and active provider names (no keys/secrets)."""

    last_capture_at: datetime | None
    captured_this_week: int
    pending_review_count: int
    active_count: int
    llm_provider: str
    embeddings_provider: str


@dataclass(frozen=True)
class AboutPageData:
    """Data for the 'What Cairn knows about you' console page."""

    grouped_memories: list[tuple[str, list[MemoryListItem]]]
    history_by_memory_id: dict[uuid.UUID, list[SupersededHistoryEntry]]
    summary: ActivitySummary


@dataclass(frozen=True)
class ReviewQueuePage:
    """Paginated slice of quarantined items for the console review queue."""

    items: list[ReviewQueueItem]
    next_cursor: str | None = None


def list_console_keys(db: Session, *, user_id: uuid.UUID) -> list[ConsoleKeyView]:
    """List a user's API keys along with each key's current quarantined memory count (T11)."""
    keys = list(
        db.execute(
            select(ApiKey)
            .where(ApiKey.user_id == user_id)
            .order_by(ApiKey.created_at.desc(), ApiKey.id.desc())
        )
        .scalars()
        .all()
    )
    count_rows = db.execute(
        select(Memory.created_by_key_id, func.count(Memory.id))
        .where(
            Memory.user_id == user_id,
            Memory.status == "quarantined",
            Memory.created_by_key_id.is_not(None),
        )
        .group_by(Memory.created_by_key_id)
    ).all()
    counts_by_key: dict[uuid.UUID, int] = {
        key_id: int(cnt) for key_id, cnt in count_rows if key_id is not None
    }
    return [
        ConsoleKeyView(
            id=row.id,
            name=row.name,
            kind=cast(KeyKind, row.kind),
            max_trust=cast(TrustLevel, row.max_trust),
            key_prefix=row.key_prefix,
            created_at=row.created_at,
            last_used_at=row.last_used_at,
            revoked_at=row.revoked_at,
            quarantined_count=counts_by_key.get(row.id, 0),
        )
        for row in keys
    ]


def create_console_key(
    db: Session,
    *,
    user_id: uuid.UUID,
    name: str,
    kind: str,
    max_trust: str,
) -> tuple[ApiKey, str]:
    """Validate inputs, create one API key for user_id, commit, and return (row, raw_key)."""
    cleaned_name = name.strip()
    if not cleaned_name or len(cleaned_name) > 128:
        raise InvalidRequestError("Key name must be between 1 and 128 characters.")
    if kind not in KEY_KINDS:
        raise InvalidRequestError("Invalid API key kind.")
    if max_trust not in TRUST_ORDER:
        raise InvalidRequestError("Invalid max_trust level.")
    row, raw_key = create_api_key(
        db,
        user_id=user_id,
        name=cleaned_name,
        kind=cast(KeyKind, kind),
        max_trust=max_trust,
    )
    db.commit()
    db.refresh(row)
    return row, raw_key


def revoke_console_key(
    db: Session,
    *,
    user_id: uuid.UUID,
    key_id: uuid.UUID,
) -> ApiKey:
    """Revoke a user-owned API key by setting revoked_at (Rule T11: 404 across users)."""
    key_row = db.execute(
        select(ApiKey).where(ApiKey.id == key_id, ApiKey.user_id == user_id)
    ).scalar_one_or_none()
    if key_row is None:
        raise NotFoundError("API key not found.")
    if key_row.revoked_at is None:
        key_row.revoked_at = datetime.now(UTC)
        db.commit()
    return key_row


def list_review_queue(
    db: Session,
    *,
    user_id: uuid.UUID,
    limit: int = REVIEW_QUEUE_PAGE_SIZE,
    cursor: str | None = None,
) -> ReviewQueuePage:
    """List one page of quarantined memories and compute read-only candidates for visible rows (T11)."""
    if isinstance(limit, bool) or limit < 1 or limit > MAX_LIST_LIMIT:
        raise InvalidRequestError(f"limit must be between 1 and {MAX_LIST_LIMIT}.")

    stmt = select(Memory).where(Memory.user_id == user_id, Memory.status == "quarantined")
    if cursor is not None:
        cursor_ts, cursor_id = decode_memory_cursor(cursor)
        stmt = stmt.where(
            or_(
                Memory.created_at < cursor_ts,
                (Memory.created_at == cursor_ts) & (Memory.id < cursor_id),
            )
        )

    fetched = list(
        db.execute(stmt.order_by(Memory.created_at.desc(), Memory.id.desc()).limit(limit + 1))
        .scalars()
        .all()
    )
    has_more = len(fetched) > limit
    rows = fetched[:limit]
    if not rows:
        return ReviewQueuePage(items=[], next_cursor=None)
    next_cursor = encode_memory_cursor(rows[-1].created_at, rows[-1].id) if has_more else None

    memory_ids = [row.id for row in rows]
    events = list(
        db.execute(
            select(MemoryEvent)
            .where(
                MemoryEvent.user_id == user_id,
                MemoryEvent.memory_id.in_(memory_ids),
                MemoryEvent.event == "quarantined",
            )
            .order_by(MemoryEvent.created_at.desc(), MemoryEvent.id.desc())
        )
        .scalars()
        .all()
    )
    reason_by_id: dict[uuid.UUID, str] = {}
    for evt in events:
        if evt.memory_id is not None and evt.memory_id not in reason_by_id:
            raw_reason = evt.detail.get("reason")
            reason_by_id[evt.memory_id] = (
                str(raw_reason) if isinstance(raw_reason, str) and raw_reason else "quarantined"
            )

    key_ids = [row.created_by_key_id for row in rows if row.created_by_key_id is not None]
    key_name_by_id: dict[uuid.UUID, str] = {}
    if key_ids:
        key_rows = db.execute(
            select(ApiKey.id, ApiKey.name).where(
                ApiKey.user_id == user_id,
                ApiKey.id.in_(key_ids),
            )
        ).all()
        key_name_by_id = {kid: kname for kid, kname in key_rows}

    items: list[ReviewQueueItem] = []
    for row in rows:
        candidates = find_supersession_candidates(
            db,
            user_id=user_id,
            container_tag=row.container_tag,
            embedding=[float(val) for val in row.embedding],
            subject=row.subject,
            attribute=cast(FactAttribute, row.attribute),
            exclude_memory_id=row.id,
        )
        similar_views = [
            SimilarActiveMemoryView(
                id=cand.id,
                fact=cand.fact,
                source=cast(SourceType, cand.source),
                trust=cast(TrustLevel, cand.effective_trust),
            )
            for cand in candidates
        ]
        items.append(
            ReviewQueueItem(
                id=row.id,
                fact=row.fact,
                container_tag=row.container_tag,
                kind=cast(FactKind, row.kind),
                attribute=cast(FactAttribute, row.attribute),
                confidence=row.confidence,
                sensitive=row.sensitive,
                source=cast(SourceType, row.source),
                client_source=cast(ClientSource, row.client_source),
                conversation_id=row.conversation_id,
                trust=cast(TrustLevel, row.effective_trust),
                is_instruction=row.is_instruction,
                created_at=row.created_at,
                reason=reason_by_id.get(row.id, "quarantined"),
                created_by_key_id=row.created_by_key_id,
                created_by_key_name=(
                    key_name_by_id.get(row.created_by_key_id)
                    if row.created_by_key_id is not None
                    else None
                ),
                similar_active_facts=similar_views,
            )
        )
    return ReviewQueuePage(items=items, next_cursor=next_cursor)


def group_review_items(items: list[ReviewQueueItem]) -> list[ReviewBatchGroup]:
    """Group quarantined review items by (client_source, conversation_id) preserving order."""
    grouped: dict[tuple[ClientSource, str | None], list[ReviewQueueItem]] = {}
    for item in items:
        key = (item.client_source, item.conversation_id)
        grouped.setdefault(key, []).append(item)

    groups: list[ReviewBatchGroup] = []
    for (client_source, conversation_id), bucket in grouped.items():
        if conversation_id:
            label = f"{client_source} - conversation {conversation_id}"
        else:
            label = f"{client_source} - unlinked"
        groups.append(
            ReviewBatchGroup(
                client_source=client_source,
                conversation_id=conversation_id,
                group_label=label,
                total_count=len(bucket),
                items=bucket,
            )
        )
    return groups


def approve_memory(
    db: Session,
    *,
    provider: LLMProvider,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
) -> str:
    """Promote a quarantined memory for a console user and run S1-S3 without trust check (S4)."""
    initial_mem = _load_user_memory(db, user_id=user_id, memory_id=memory_id)
    container_tag = initial_mem.container_tag
    try:
        db.execute(text("SET LOCAL lock_timeout = '5s'"))
        db.execute(text("SET LOCAL idle_in_transaction_session_timeout = '60s'"))
        acquire_container_lock(db, user_id, container_tag)

        mem = db.execute(
            select(Memory)
            .where(Memory.id == memory_id, Memory.user_id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if mem is None:
            raise NotFoundError("Memory not found.")
        if mem.status != "quarantined":
            raise InvalidRequestError("Only quarantined memories can be approved.")

        _stored_mem, outcome = resolve_and_store_active_fact(
            db,
            provider=provider,
            user_id=user_id,
            container_tag=mem.container_tag,
            fact=mem.fact,
            kind=cast(FactKind, mem.kind),
            attribute=cast(FactAttribute, mem.attribute),
            subject=mem.subject,
            confidence=mem.confidence,
            sensitive=mem.sensitive,
            embedding=[float(val) for val in mem.embedding],
            source=cast(SourceType, mem.source),
            client_source=cast(ClientSource, mem.client_source),
            conversation_id=mem.conversation_id,
            message_id=mem.message_id,
            declared_trust=cast(TrustLevel, mem.declared_trust),
            effective_trust=cast(TrustLevel, mem.effective_trust),
            is_instruction=mem.is_instruction,
            actor=f"user:{user_id}",
            raw_input_id=mem.raw_input_id,
            created_by_key_id=mem.created_by_key_id,
            respect_trust_comparison=False,
            exclude_memory_id=mem.id,
            existing_memory=mem,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return "duplicate" if outcome == "duplicate" else "active"


def approve_review_batch(
    db: Session,
    *,
    provider: LLMProvider,
    user_id: uuid.UUID,
    client_source: str,
    conversation_id: str | None = None,
    limit: int = 100,
) -> int:
    """Approve quarantined memories belonging to one import/client batch (T7, S4)."""
    stmt = select(Memory.id).where(
        Memory.user_id == user_id,
        Memory.status == "quarantined",
        Memory.client_source == client_source,
    )
    if conversation_id is not None and conversation_id.strip():
        stmt = stmt.where(Memory.conversation_id == conversation_id.strip())
    else:
        stmt = stmt.where(Memory.conversation_id.is_(None))
    target_ids = list(
        db.execute(stmt.order_by(Memory.created_at.asc(), Memory.id.asc()).limit(limit)).scalars()
    )
    approved_count = 0
    for mem_id in target_ids:
        approve_memory(db, provider=provider, user_id=user_id, memory_id=mem_id)
        approved_count += 1
    return approved_count


def reject_memory(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
) -> None:
    """Reject a quarantined memory owned by the signed-in console user (T7, T11)."""
    mem = _load_user_memory(db, user_id=user_id, memory_id=memory_id)
    if mem.status != "quarantined":
        raise InvalidRequestError("Only quarantined memories can be rejected.")
    mem.status = "rejected"
    mem.updated_at = datetime.now(UTC)
    db.add(
        MemoryEvent(
            user_id=user_id,
            memory_id=mem.id,
            event="rejected",
            actor=f"user:{user_id}",
            detail={"previous_status": "quarantined"},
        )
    )
    db.commit()


def reject_all_quarantined_for_key(
    db: Session,
    *,
    user_id: uuid.UUID,
    key_id: uuid.UUID,
) -> int:
    """Reject all quarantined memories created by one user-owned API key (T7, T11)."""
    key_row = db.execute(
        select(ApiKey).where(ApiKey.id == key_id, ApiKey.user_id == user_id)
    ).scalar_one_or_none()
    if key_row is None:
        raise NotFoundError("API key not found.")

    rows = list(
        db.execute(
            select(Memory).where(
                Memory.user_id == user_id,
                Memory.created_by_key_id == key_id,
                Memory.status == "quarantined",
            )
        )
        .scalars()
        .all()
    )
    now = datetime.now(UTC)
    for row in rows:
        row.status = "rejected"
        row.updated_at = now
        db.add(
            MemoryEvent(
                user_id=user_id,
                memory_id=row.id,
                event="rejected",
                actor=f"user:{user_id}",
                detail={"reason": "bulk_key_reject", "key_id": str(key_id)},
            )
        )
    db.commit()
    return len(rows)


def restore_superseded_memory(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
) -> None:
    """Restore a superseded memory to active for a console user, superseding its active replacer."""
    initial_mem = _load_user_memory(db, user_id=user_id, memory_id=memory_id)
    container_tag = initial_mem.container_tag
    try:
        db.execute(text("SET LOCAL lock_timeout = '5s'"))
        db.execute(text("SET LOCAL idle_in_transaction_session_timeout = '60s'"))
        acquire_container_lock(db, user_id, container_tag)

        mem = db.execute(
            select(Memory)
            .where(Memory.id == memory_id, Memory.user_id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if mem is None:
            raise NotFoundError("Memory not found.")
        if mem.status != "superseded":
            raise InvalidRequestError("Only superseded memories can be restored.")

        now = datetime.now(UTC)
        old_superseded_by = mem.superseded_by
        if old_superseded_by is not None and old_superseded_by != mem.id:
            replacer = db.execute(
                select(Memory)
                .where(Memory.id == old_superseded_by, Memory.user_id == user_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if replacer is not None and replacer.status == "active":
                replacer.status = "superseded"
                replacer.superseded_by = mem.id
                replacer.updated_at = now
                db.add(
                    MemoryEvent(
                        user_id=user_id,
                        memory_id=replacer.id,
                        event="superseded",
                        actor=f"user:{user_id}",
                        detail={
                            "superseded_by": str(mem.id),
                            "reason": "restored_prior_memory",
                        },
                    )
                )

        mem.status = "active"
        mem.superseded_by = None
        mem.approved_at = now
        mem.approved_by_user = True
        mem.updated_at = now
        db.add(
            MemoryEvent(
                user_id=user_id,
                memory_id=mem.id,
                event="approved",
                actor=f"user:{user_id}",
                detail={
                    "action": "restored",
                    "previous_status": "superseded",
                    "previous_superseded_by": (
                        str(old_superseded_by) if old_superseded_by is not None else None
                    ),
                },
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        raise


@dataclass(frozen=True)
class RawInputView:
    """Console view of a stored raw_inputs row with referencing memory count."""

    id: uuid.UUID
    container_tag: str
    declared_source: SourceType
    content_preview: str
    char_count: int
    memory_count: int
    created_at: datetime
    status: str
    attempts: int
    locked_at: datetime | None
    last_error: str | None


@dataclass(frozen=True)
class RawInputPage:
    """Paginated console view of user raw_inputs plus active retention policy days."""

    items: list[RawInputView]
    next_cursor: str | None
    retention_days: int


def list_console_raw_inputs(
    db: Session,
    *,
    user_id: uuid.UUID,
    limit: int = REVIEW_QUEUE_PAGE_SIZE,
    cursor: str | None = None,
) -> RawInputPage:
    """List paginated raw_inputs owned by user_id with referencing memory counts (Rule T11)."""
    if isinstance(limit, bool) or limit < 1 or limit > MAX_LIST_LIMIT:
        raise InvalidRequestError(f"limit must be between 1 and {MAX_LIST_LIMIT}.")

    stmt = select(RawInput).where(RawInput.user_id == user_id)
    if cursor is not None:
        cursor_ts, cursor_id = decode_memory_cursor(cursor)
        stmt = stmt.where(
            or_(
                RawInput.created_at < cursor_ts,
                (RawInput.created_at == cursor_ts) & (RawInput.id < cursor_id),
            )
        )

    fetched = list(
        db.execute(stmt.order_by(RawInput.created_at.desc(), RawInput.id.desc()).limit(limit + 1))
        .scalars()
        .all()
    )
    has_more = len(fetched) > limit
    rows = fetched[:limit]
    retention_days = get_settings().RAW_INPUT_RETENTION_DAYS
    if not rows:
        return RawInputPage(items=[], next_cursor=None, retention_days=retention_days)

    next_cursor = encode_memory_cursor(rows[-1].created_at, rows[-1].id) if has_more else None
    raw_ids = [row.id for row in rows]
    ref_rows = db.execute(
        select(Memory.raw_input_id, func.count(Memory.id))
        .where(
            Memory.user_id == user_id,
            Memory.raw_input_id.in_(raw_ids),
        )
        .group_by(Memory.raw_input_id)
    ).all()
    ref_counts = {rid: int(cnt) for rid, cnt in ref_rows if rid is not None}

    views: list[RawInputView] = []
    for row in rows:
        collapsed = " ".join(row.content.split())
        preview = collapsed if len(collapsed) <= 140 else f"{collapsed[:137]}..."
        views.append(
            RawInputView(
                id=row.id,
                container_tag=row.container_tag,
                declared_source=cast(SourceType, row.declared_source),
                content_preview=preview,
                char_count=len(row.content),
                memory_count=ref_counts.get(row.id, 0),
                created_at=row.created_at,
                status=row.status,
                attempts=row.attempts,
                locked_at=row.locked_at,
                last_error=row.last_error,
            )
        )
    return RawInputPage(items=views, next_cursor=next_cursor, retention_days=retention_days)


def requeue_console_raw_input(
    db: Session,
    *,
    user_id: uuid.UUID,
    raw_input_id: uuid.UUID,
    now: datetime | None = None,
) -> RawInput:
    """Reset a user-owned raw_inputs row to pending for worker reprocessing (T10, T11)."""
    raw_row = db.execute(
        select(RawInput).where(RawInput.id == raw_input_id, RawInput.user_id == user_id)
    ).scalar_one_or_none()
    if raw_row is None:
        raise NotFoundError("Raw input not found.")

    current_time = now if now is not None else datetime.now(UTC)
    previous_status = raw_row.status
    previous_attempts = raw_row.attempts

    raw_row.status = "pending"
    raw_row.locked_at = None
    raw_row.locked_by = None
    raw_row.next_attempt_at = current_time
    raw_row.last_error = None
    if previous_status == "failed":
        raw_row.attempts = 0

    db.add(
        MemoryEvent(
            user_id=user_id,
            memory_id=None,
            event="requeued",
            actor=f"user:{user_id}",
            detail={
                "raw_input_id": str(raw_row.id),
                "previous_status": previous_status,
                "previous_attempts": previous_attempts,
                "source": "console",
            },
        )
    )
    db.commit()
    db.refresh(raw_row)
    return raw_row


def delete_console_raw_input(
    db: Session,
    *,
    user_id: uuid.UUID,
    raw_input_id: uuid.UUID,
) -> None:
    """Hard-delete a user-owned raw_inputs row while preserving derived memories (T11)."""
    raw_row = db.execute(
        select(RawInput).where(RawInput.id == raw_input_id, RawInput.user_id == user_id)
    ).scalar_one_or_none()
    if raw_row is None:
        raise NotFoundError("Raw input not found.")
    db.execute(
        update(Memory)
        .where(Memory.user_id == user_id, Memory.raw_input_id == raw_input_id)
        .values(raw_input_id=None)
    )
    db.delete(raw_row)
    db.commit()


def purge_expired_raw_inputs(
    db: Session,
    *,
    user_id: uuid.UUID,
    retention_days: int | None = None,
    now: datetime | None = None,
) -> int:
    """Delete unreferenced raw_inputs older than retention_days for user_id (Rule T11)."""
    days = retention_days if retention_days is not None else get_settings().RAW_INPUT_RETENTION_DAYS
    current_time = now if now is not None else datetime.now(UTC)
    cutoff = current_time - timedelta(days=days)
    referenced_exists = (
        select(Memory.id)
        .where(Memory.user_id == user_id, Memory.raw_input_id == RawInput.id)
        .exists()
    )
    result = db.execute(
        delete(RawInput).where(
            RawInput.user_id == user_id,
            RawInput.created_at < cutoff,
            ~referenced_exists,
        )
    )
    db.commit()
    return int(result.rowcount or 0) if isinstance(result, CursorResult) else 0


def get_activity_summary(
    db: Session,
    *,
    user_id: uuid.UUID,
    now: datetime | None = None,
) -> ActivitySummary:
    """Return user-scoped capture counts, pending review count, and provider names (T10, T11)."""
    current_time = now if now is not None else datetime.now(UTC)
    week_ago = current_time - timedelta(days=7)

    last_capture_at = db.execute(
        select(func.max(Memory.created_at)).where(Memory.user_id == user_id)
    ).scalar_one_or_none()
    if last_capture_at is None:
        last_capture_at = db.execute(
            select(func.max(RawInput.created_at)).where(RawInput.user_id == user_id)
        ).scalar_one_or_none()

    captured_this_week = int(
        db.execute(
            select(func.count(Memory.id)).where(
                Memory.user_id == user_id,
                Memory.created_at >= week_ago,
            )
        ).scalar_one()
    )
    pending_review_count = int(
        db.execute(
            select(func.count(Memory.id)).where(
                Memory.user_id == user_id,
                Memory.status == "quarantined",
            )
        ).scalar_one()
    )
    active_count = int(
        db.execute(
            select(func.count(Memory.id)).where(
                Memory.user_id == user_id,
                Memory.status == "active",
            )
        ).scalar_one()
    )
    provider_names = get_provider_health_names(get_settings())
    return ActivitySummary(
        last_capture_at=last_capture_at,
        captured_this_week=captured_this_week,
        pending_review_count=pending_review_count,
        active_count=active_count,
        llm_provider=provider_names["llm"],
        embeddings_provider=provider_names["embeddings"],
    )


def get_supersession_history_for_memories(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_ids: list[uuid.UUID],
) -> dict[uuid.UUID, list[SupersededHistoryEntry]]:
    """Return prior superseded facts grouped by the active memory ID that replaced them (T11)."""
    if not memory_ids:
        return {}
    rows = list(
        db.execute(
            select(Memory)
            .where(
                Memory.user_id == user_id,
                Memory.status == "superseded",
                Memory.superseded_by.in_(memory_ids),
            )
            .order_by(Memory.updated_at.desc(), Memory.id.desc())
        )
        .scalars()
        .all()
    )
    history: dict[uuid.UUID, list[SupersededHistoryEntry]] = {}
    for row in rows:
        if row.superseded_by is None:
            continue
        history.setdefault(row.superseded_by, []).append(
            SupersededHistoryEntry(
                id=row.id,
                fact=row.fact,
                superseded_at=row.updated_at,
            )
        )
    return history


def get_console_about_summary(
    db: Session,
    *,
    user_id: uuid.UUID,
    now: datetime | None = None,
) -> AboutPageData:
    """Return active memories grouped by attribute, supersession history, and activity summary."""
    rows = list(
        db.execute(
            select(Memory)
            .where(Memory.user_id == user_id, Memory.status == "active")
            .order_by(Memory.updated_at.desc(), Memory.id.desc())
            .limit(200)
        )
        .scalars()
        .all()
    )
    by_attr: dict[str, list[MemoryListItem]] = {}
    for row in rows:
        by_attr.setdefault(row.attribute, []).append(_to_memory_list_item(row))

    ordered_groups: list[tuple[str, list[MemoryListItem]]] = []
    for attr in FACT_ATTRIBUTES:
        items = by_attr.get(attr)
        if items:
            ordered_groups.append((attr, items))

    history = get_supersession_history_for_memories(
        db,
        user_id=user_id,
        memory_ids=[row.id for row in rows],
    )
    summary = get_activity_summary(db, user_id=user_id, now=now)
    return AboutPageData(
        grouped_memories=ordered_groups,
        history_by_memory_id=history,
        summary=summary,
    )


def edit_console_memory(
    db: Session,
    *,
    provider: LLMProvider,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
    fact_text: str,
) -> Memory:
    """Edit a user-owned memory's fact text in the console and re-embed it (T10, T11)."""
    cleaned = fact_text.strip()
    if not cleaned or len(cleaned) > MAX_FACT_CHARS:
        raise InvalidRequestError(f"Fact must be between 1 and {MAX_FACT_CHARS} characters.")
    mem = _load_user_memory(db, user_id=user_id, memory_id=memory_id)
    embeddings = provider.embed([cleaned], task="search_document")
    if not embeddings:
        raise InvalidRequestError("Failed to compute embedding for edited memory.")
    mem.fact = cleaned
    mem.embedding = embeddings[0]
    mem.updated_at = datetime.now(UTC)
    db.add(
        MemoryEvent(
            user_id=user_id,
            memory_id=mem.id,
            event="approved",
            actor=f"user:{user_id}",
            detail={"action": "edited"},
        )
    )
    db.commit()
    db.refresh(mem)
    return mem


def revoke_all_user_sessions(db: Session, *, user_id: uuid.UUID) -> int:
    """Bump User.session_version so all existing cairn_session cookies invalidate immediately."""
    user = db.get(User, user_id)
    if user is None:
        raise NotFoundError("User not found.")
    user.session_version += 1
    db.commit()
    return user.session_version
