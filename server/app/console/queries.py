"""Read-only SQLAlchemy queries supporting the Stitch console display routes (Rule T11)."""

from __future__ import annotations

import base64
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.config import get_provider_health_names, get_settings
from app.errors import InvalidRequestError, NotFoundError
from app.memory import service
from app.models import Memory, RawInput, User

_CLIENT_SOURCE_LABELS: dict[str, str] = {
    "claude_desktop": "Claude Desktop",
    "claude_code": "Claude Code",
    "export": "Import tool",
    "other": "Other",
}

_KIND_LABELS: dict[str, str] = {
    "fact": "Fact",
    "preference": "Preference",
    "decision": "Decision",
    "project": "Project",
    "goal": "Goal",
    "stable": "Fact",
    "recent": "Fact",
}

_STATUS_LABELS: dict[str, str] = {
    "active": "Active",
    "quarantined": "In review",
    "superseded": "Replaced",
    "rejected": "Rejected",
}

_PROVIDER_DISPLAY_NAMES: dict[str, str] = {
    "anthropic": "Anthropic",
    "voyage": "Voyage",
    "ollama": "Ollama",
    "fake": "Fake (local test)",
}


def format_client_source_label(client_source: str) -> str:
    """Return human label for Memory.client_source / RawInput.client_source."""
    return _CLIENT_SOURCE_LABELS.get(client_source, "Other")


def format_kind_label(kind: str) -> str:
    """Return display category label matching Stitch Timeline chips."""
    return _KIND_LABELS.get(kind, "Fact")


def format_status_label(status: str) -> str:
    """Return display badge label for memory status."""
    return _STATUS_LABELS.get(status, status.capitalize())


def format_provider_label(provider_key: str) -> str:
    """Return human label for configured provider identifier."""
    return _PROVIDER_DISPLAY_NAMES.get(provider_key, provider_key.capitalize())


def format_relative_time(ts: datetime | None, *, now: datetime | None = None) -> str:
    """Format timestamp relative to now ('Just now', '2 hours ago', '3 days ago', or 'Never')."""
    if ts is None:
        return "Never"
    current = now if now is not None else datetime.now(UTC)
    target = ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)
    delta = current - target
    seconds = int(delta.total_seconds())
    if seconds < 60:
        return "Just now"
    minutes = seconds // 60
    if minutes < 60:
        return "1 minute ago" if minutes == 1 else f"{minutes} minutes ago"
    hours = minutes // 60
    if hours < 24:
        return "1 hour ago" if hours == 1 else f"{hours} hours ago"
    days = delta.days
    if days < 30:
        return "1 day ago" if days == 1 else f"{days} days ago"
    return target.strftime("%b %-d, %Y")


def extract_user_greeting(user: User | None) -> tuple[str, str]:
    """Return (first_name, avatar_initial) for the signed-in user."""
    if user is None:
        return "there", "?"
    if user.name and user.name.strip():
        first = user.name.strip().split()[0]
    else:
        first = user.email.split("@", 1)[0] if user.email else "there"
    initial = first[0].upper() if first else "U"
    return first, initial


def get_sidebar_pending_count(db: Session, *, user_id: uuid.UUID) -> int:
    """Return user-scoped quarantined memory count for the sidebar badge (Rule T11)."""
    return int(
        db.execute(
            select(func.count(Memory.id)).where(
                Memory.user_id == user_id,
                Memory.status == "quarantined",
            )
        ).scalar_one()
    )


@dataclass(frozen=True)
class OverviewRecentItem:
    """One recent memory entry shown in the Overview recent-activity list."""

    id: uuid.UUID
    fact: str
    status: str
    status_label: str
    client_label: str
    time_label: str
    created_at: datetime


@dataclass(frozen=True)
class OverviewData:
    """Live Overview dashboard metrics and recent activity for one user (Rule T11)."""

    active_count: int
    pending_review_count: int
    replaced_count: int
    last_capture_at: datetime | None
    last_capture_relative: str
    recent_items: list[OverviewRecentItem]
    llm_provider_label: str
    embeddings_provider_label: str


def _format_recent_time(ts: datetime, *, now: datetime) -> str:
    target = ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)
    ref = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    if target.date() == ref.date():
        return target.strftime("%H:%M")
    return target.strftime("%b %-d")


def get_overview_data(
    db: Session,
    *,
    user_id: uuid.UUID,
    now: datetime | None = None,
) -> OverviewData:
    """Query live stat counts, last capture timestamp, recent 5 memories, and providers."""
    current = now if now is not None else datetime.now(UTC)

    status_rows = db.execute(
        select(Memory.status, func.count(Memory.id))
        .where(Memory.user_id == user_id)
        .group_by(Memory.status)
    ).all()
    counts = {str(status): int(cnt) for status, cnt in status_rows}
    active_count = counts.get("active", 0)
    pending_review_count = counts.get("quarantined", 0)
    replaced_count = counts.get("superseded", 0)

    last_capture_at = db.execute(
        select(func.max(RawInput.created_at)).where(RawInput.user_id == user_id)
    ).scalar_one_or_none()
    if last_capture_at is None:
        last_capture_at = db.execute(
            select(func.max(Memory.created_at)).where(Memory.user_id == user_id)
        ).scalar_one_or_none()

    recent_rows = list(
        db.execute(
            select(Memory)
            .where(Memory.user_id == user_id)
            .order_by(Memory.created_at.desc(), Memory.id.desc())
            .limit(5)
        )
        .scalars()
        .all()
    )
    recent_items = [
        OverviewRecentItem(
            id=row.id,
            fact=row.fact,
            status=row.status,
            status_label=format_status_label(row.status),
            client_label=format_client_source_label(row.client_source),
            time_label=_format_recent_time(row.created_at, now=current),
            created_at=row.created_at,
        )
        for row in recent_rows
    ]

    providers = get_provider_health_names(get_settings())
    return OverviewData(
        active_count=active_count,
        pending_review_count=pending_review_count,
        replaced_count=replaced_count,
        last_capture_at=last_capture_at,
        last_capture_relative=format_relative_time(last_capture_at, now=current),
        recent_items=recent_items,
        llm_provider_label=format_provider_label(providers["llm"]),
        embeddings_provider_label=format_provider_label(providers["embeddings"]),
    )


def build_default_date_window(days: int = 30, *, now: datetime | None = None) -> tuple[str, str]:
    """Return ISO YYYY-MM-DD (from, to) strings when computing preset windows."""
    current = (now if now is not None else datetime.now(UTC)).date()
    return (current - timedelta(days=days)).isoformat(), current.isoformat()


_RAW_STATUS_LABELS: dict[str, str] = {
    "pending": "Pending",
    "pending_extraction": "Pending",
    "processing": "Processing",
    "processed": "Done",
    "completed": "Done",
    "failed": "Failed",
}


def _format_raw_error_summary(raw_error: str | None) -> str | None:
    """Return a concise one-line error summary without stack traces."""
    if not raw_error:
        return None
    first_line = raw_error.strip().splitlines()[0].strip()
    if not first_line or "traceback" in first_line.lower():
        return "Extraction failed."
    if len(first_line) > 120:
        return f"{first_line[:117]}..."
    return first_line


def _format_table_datetime(ts: datetime | None) -> str:
    """Format timestamps concisely as 'Dec 9, 14:20' (or 'Never')."""
    if ts is None:
        return "Never"
    target = ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)
    return target.strftime("%b %-d, %H:%M")


def _format_short_date(ts: datetime | None) -> str:
    """Format dates concisely as 'Dec 1'."""
    if ts is None:
        return "—"
    target = ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)
    return target.strftime("%b %-d")


@dataclass(frozen=True)
class RawInputCounts:
    """Counts per pipeline status for one user's raw inputs."""

    pending: int
    processing: int
    done: int
    failed: int
    total: int


@dataclass(frozen=True)
class RawInputRowView:
    """Display row for /raw-inputs intentionally omitting message text (Rule 6)."""

    id: uuid.UUID
    received_label: str
    client_source: str
    client_label: str
    status: str
    status_label: str
    attempts: int
    error_summary: str | None


@dataclass(frozen=True)
class RawInputFilteredPage:
    """Filtered page result for /raw-inputs."""

    items: list[RawInputRowView]
    counts: RawInputCounts
    next_cursor: str | None
    retention_days: int
    q: str
    selected_status: str


def list_console_raw_inputs_filtered(
    db: Session,
    *,
    user_id: uuid.UUID,
    q: str = "",
    status: str = "",
    limit: int = service.REVIEW_QUEUE_PAGE_SIZE,
    cursor: str | None = None,
) -> RawInputFilteredPage:
    """Return filtered paginated raw_inputs metadata without message bodies."""
    count_rows = db.execute(
        select(RawInput.status, func.count(RawInput.id))
        .where(RawInput.user_id == user_id)
        .group_by(RawInput.status)
    ).all()
    raw_counts = {str(st): int(cnt) for st, cnt in count_rows}
    pending = raw_counts.get("pending", 0) + raw_counts.get("pending_extraction", 0)
    processing = raw_counts.get("processing", 0)
    done = raw_counts.get("processed", 0) + raw_counts.get("completed", 0)
    failed = raw_counts.get("failed", 0)
    counts = RawInputCounts(
        pending=pending,
        processing=processing,
        done=done,
        failed=failed,
        total=pending + processing + done + failed,
    )

    cleaned_status = status.strip().lower()
    cleaned_q = q.strip()
    stmt = select(RawInput).where(RawInput.user_id == user_id)
    if cleaned_status == "pending":
        stmt = stmt.where(RawInput.status.in_(["pending", "pending_extraction"]))
    elif cleaned_status == "processing":
        stmt = stmt.where(RawInput.status == "processing")
    elif cleaned_status in ("done", "processed", "completed"):
        cleaned_status = "done"
        stmt = stmt.where(RawInput.status.in_(["processed", "completed"]))
    elif cleaned_status == "failed":
        stmt = stmt.where(RawInput.status == "failed")
    else:
        cleaned_status = ""

    if cleaned_q:
        pattern = f"%{cleaned_q}%"
        stmt = stmt.where(
            or_(
                RawInput.content.ilike(pattern),
                RawInput.last_error.ilike(pattern),
                RawInput.client_source.ilike(pattern),
                RawInput.declared_source.ilike(pattern),
                RawInput.container_tag.ilike(pattern),
                RawInput.conversation_id.ilike(pattern),
            )
        )

    if cursor:
        cursor_ts, cursor_id = _decode_cursor(cursor)
        stmt = stmt.where(
            or_(
                RawInput.created_at < cursor_ts,
                (RawInput.created_at == cursor_ts) & (RawInput.id < cursor_id),
            )
        )

    stmt = stmt.order_by(RawInput.created_at.desc(), RawInput.id.desc()).limit(limit + 1)
    rows = list(db.execute(stmt).scalars().all())
    has_more = len(rows) > limit
    if has_more:
        rows = rows[:limit]
    next_cursor = _encode_cursor(rows[-1].created_at, rows[-1].id) if has_more and rows else None

    items = [
        RawInputRowView(
            id=row.id,
            received_label=_format_table_datetime(row.created_at),
            client_source=row.client_source,
            client_label=format_client_source_label(row.client_source),
            status=row.status,
            status_label=_RAW_STATUS_LABELS.get(row.status, row.status.capitalize()),
            attempts=row.attempts,
            error_summary=_format_raw_error_summary(row.last_error)
            if row.status == "failed"
            else None,
        )
        for row in rows
    ]

    return RawInputFilteredPage(
        items=items,
        counts=counts,
        next_cursor=next_cursor,
        retention_days=get_settings().RAW_INPUT_RETENTION_DAYS,
        q=cleaned_q,
        selected_status=cleaned_status,
    )


def get_raw_input_text(
    db: Session,
    *,
    user_id: uuid.UUID,
    raw_input_id: uuid.UUID,
) -> str:
    """Return raw message text for one user-owned row (Rule T11 -> 404 across users)."""
    content = db.execute(
        select(RawInput.content).where(
            RawInput.id == raw_input_id,
            RawInput.user_id == user_id,
        )
    ).scalar_one_or_none()
    if content is None:
        raise NotFoundError("Raw input was not found.")
    return content


_KEY_TYPE_LABELS: dict[str, str] = {
    "app": "Assistant",
    "assistant": "Assistant",
    "self_chat": "Self-capture",
    "export": "Export",
}

_KEY_TYPE_TOOLTIPS: dict[str, str] = {
    "app": "Assistant: general apps. Saves wait for review unless elevated.",
    "assistant": "Assistant: general apps. Saves wait for review.",
    "self_chat": "Self-capture: your own chats. Can save automatically under set rules.",
    "export": "Export: imports from your data export file.",
}


@dataclass(frozen=True)
class ConsoleKeyView:
    """Stitch table display view for one user API key."""

    id: uuid.UUID
    name: str
    key_prefix: str
    kind: str
    type_label: str
    type_tooltip: str
    max_trust: str
    is_active: bool
    status_label: str
    created_label: str
    last_used_label: str
    quarantined_count: int


def _encode_cursor(ts: datetime, item_id: uuid.UUID) -> str:
    """Encode a keyset (timestamp, uuid) pair safely into an opaque URL token."""
    raw = f"{ts.isoformat()}|{item_id}".encode()
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor(token: str) -> tuple[datetime, uuid.UUID]:
    """Decode an opaque keyset pagination cursor back into (datetime, uuid)."""
    try:
        decoded = base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8")
        ts_part, id_part = decoded.split("|", 1)
        return datetime.fromisoformat(ts_part), uuid.UUID(id_part)
    except Exception as exc:
        raise InvalidRequestError("Invalid pagination cursor.") from exc


def list_enriched_keys(
    db: Session,
    *,
    user_id: uuid.UUID,
    now: datetime | None = None,
) -> list[ConsoleKeyView]:
    """Wrap service.list_console_keys with formatted dates and Stitch labels."""
    current = now if now is not None else datetime.now(UTC)
    keys = service.list_console_keys(db, user_id=user_id)
    return [
        ConsoleKeyView(
            id=k.id,
            name=k.name,
            key_prefix=k.key_prefix,
            kind=k.kind,
            type_label=_KEY_TYPE_LABELS.get(k.kind, k.kind.capitalize()),
            type_tooltip=_KEY_TYPE_TOOLTIPS.get(k.kind, "Connected API key."),
            max_trust=k.max_trust,
            is_active=(k.revoked_at is None),
            status_label="Active" if k.revoked_at is None else "Revoked",
            created_label=_format_short_date(k.created_at),
            last_used_label=format_relative_time(k.last_used_at, now=current),
            quarantined_count=k.quarantined_count,
        )
        for k in keys
    ]


REVIEW_TABS: tuple[tuple[str, str], ...] = (
    ("all", "All"),
    ("sensitive", "Sensitive"),
    ("conflicts", "Conflicts"),
    ("low_confidence", "Low confidence"),
    ("import", "From import"),
)


def _matches_review_tab(item: service.ReviewQueueItem, tab: str) -> bool:
    if tab == "sensitive":
        return item.sensitive
    if tab == "conflicts":
        return len(item.similar_active_facts) > 0
    if tab == "low_confidence":
        return (item.confidence is not None and item.confidence < 0.70) or item.trust == "low"
    if tab == "import":
        return item.client_source == "export"
    return True


@dataclass(frozen=True)
class ReviewCardView:
    """Enriched display item for one quarantined memory in /review."""

    raw: service.ReviewQueueItem
    client_label: str
    time_label: str
    reason_category: str
    reason_label: str
    primary_conflict_fact: str | None
    bulk_skippable_reason: str | None


@dataclass(frozen=True)
class ReviewBatchSectionView:
    """Batch group section for /review."""

    header_label: str
    client_source: str
    conversation_id: str | None
    is_import: bool
    items: list[ReviewCardView]


@dataclass(frozen=True)
class ReviewFilteredData:
    """Complete filtered view model for /review."""

    selected_tab: str
    total_pending: int
    visible_count: int
    sections: list[ReviewBatchSectionView]
    next_page_url: str | None


def _build_reason_meta(item: service.ReviewQueueItem) -> tuple[str, str]:
    """Return (category_key, display_label) for the reason pill on a Review card."""
    if item.similar_active_facts:
        return "conflict", f"Conflicts with a saved memory ({item.reason})"
    if item.sensitive:
        return "sensitive", f"Sensitive · {item.reason}"
    if item.is_instruction:
        return "instruction", f"Instruction-like · {item.reason}"
    if item.client_source == "export":
        return "import", f"From import · {item.reason}"
    if item.confidence is not None and item.confidence < 0.70:
        return "low_confidence", f"Low confidence · {item.reason}"
    return "quarantined", item.reason.replace("_", " ") if item.reason else "Needs review"


def list_console_review_filtered(
    db: Session,
    *,
    user_id: uuid.UUID,
    tab: str = "all",
    cursor: str | None = None,
) -> ReviewFilteredData:
    """Build /review page view model filtered server-side by tab."""
    valid_tabs = {key for key, _ in REVIEW_TABS}
    selected_tab = tab if tab in valid_tabs else "all"
    total_pending = get_sidebar_pending_count(db, user_id=user_id)

    page = service.list_review_queue(
        db,
        user_id=user_id,
        limit=service.REVIEW_QUEUE_PAGE_SIZE,
        cursor=cursor,
    )
    filtered_items = [item for item in page.items if _matches_review_tab(item, selected_tab)]
    groups = service.group_review_items(filtered_items)

    sections: list[ReviewBatchSectionView] = []
    for grp in groups:
        cards: list[ReviewCardView] = []
        for item in grp.items:
            reason_category, reason_label = _build_reason_meta(item)
            conflict_fact = item.similar_active_facts[0].fact if item.similar_active_facts else None
            skip_reason = (
                "Sensitive items must be reviewed individually." if item.sensitive else None
            )
            cards.append(
                ReviewCardView(
                    raw=item,
                    client_label=format_client_source_label(item.client_source),
                    time_label=_format_table_datetime(item.created_at),
                    reason_category=reason_category,
                    reason_label=reason_label,
                    primary_conflict_fact=conflict_fact,
                    bulk_skippable_reason=skip_reason,
                )
            )
        header = (
            f"Import · {grp.conversation_id or 'batch'} ({len(cards)})"
            if grp.client_source == "export"
            else f"{format_client_source_label(grp.client_source)} · "
            f"{grp.conversation_id or 'direct'} ({len(cards)})"
        )
        sections.append(
            ReviewBatchSectionView(
                header_label=header,
                client_source=grp.client_source,
                conversation_id=grp.conversation_id,
                is_import=(grp.client_source == "export"),
                items=cards,
            )
        )

    next_page_url: str | None = None
    if page.next_cursor is not None:
        next_page_url = (
            f"/review?cursor={page.next_cursor}"
            if selected_tab == "all"
            else f"/review?tab={selected_tab}&cursor={page.next_cursor}"
        )
    return ReviewFilteredData(
        selected_tab=selected_tab,
        total_pending=total_pending,
        visible_count=len(filtered_items),
        sections=sections,
        next_page_url=next_page_url,
    )
