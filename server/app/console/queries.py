"""Read-only SQLAlchemy queries supporting the Stitch console display routes (Rule T11)."""

from __future__ import annotations

import base64
import calendar
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import urlencode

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


TIMELINE_KINDS: tuple[tuple[str, str], ...] = (
    ("fact", "Fact"),
    ("preference", "Preference"),
    ("decision", "Decision"),
    ("project", "Project"),
    ("goal", "Goal"),
)

TIMELINE_STATUSES: tuple[tuple[str, str], ...] = (
    ("", "All statuses"),
    ("active", "Active"),
    ("quarantined", "Waiting for review"),
    ("superseded", "Replaced"),
    ("rejected", "Rejected"),
)

TIMELINE_SOURCES: tuple[tuple[str, str], ...] = (
    ("", "All sources"),
    ("claude_desktop", "Claude Desktop"),
    ("claude_code", "Claude Code"),
    ("export", "Import"),
    ("other", "Other"),
)

TIMELINE_PRESETS: tuple[tuple[str, str], ...] = (
    ("all", "All time"),
    ("today", "Today"),
    ("week", "This week"),
    ("month", "This month"),
    ("3m", "Last 3 months"),
    ("custom", "Custom"),
)


@dataclass(frozen=True)
class TimelineWeekNode:
    """ISO week node in Timeline left date tree."""

    key: str
    label: str
    url: str
    count: int
    is_selected: bool


@dataclass(frozen=True)
class TimelineMonthNode:
    """Calendar month node in Timeline left date tree."""

    key: str
    label: str
    url: str
    count: int
    is_selected: bool
    is_expanded: bool
    weeks: list[TimelineWeekNode]


@dataclass(frozen=True)
class TimelineYearNode:
    """Year node in Timeline left date tree."""

    year: int
    url: str
    count: int
    is_selected: bool
    is_expanded: bool
    months: list[TimelineMonthNode]


@dataclass(frozen=True)
class TimelineItemView:
    """Renderable timeline memory row + JSON payload for drawer inspection."""

    id: uuid.UUID
    fact: str
    kind: str
    kind_label: str
    attribute: str
    status: str
    status_label: str
    client_source: str
    client_label: str
    conversation_id: str | None
    time_label: str
    captured_label: str
    detail_json: str


@dataclass(frozen=True)
class TimelineDayGroup:
    """Memories captured on one calendar date."""

    header_label: str
    items: list[TimelineItemView]


@dataclass(frozen=True)
class TimelinePageData:
    """Complete view model for /timeline."""

    years: list[TimelineYearNode]
    day_groups: list[TimelineDayGroup]
    total_count: int
    summary_label: str
    selected_kinds: tuple[str, ...]
    selected_status: str
    selected_source: str
    selected_preset: str
    from_str: str
    to_str: str
    selected_week: str
    selected_month: str
    selected_year: str
    q: str
    conversation_id: str
    container_tag: str
    selected_memory_id: str
    has_active_filters: bool
    kind_toggle_urls: dict[str, str]
    reset_dates_url: str


def _parse_iso_date(raw: str) -> date | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        return date.fromisoformat(cleaned)
    except ValueError:
        return None


def _parse_iso_week(raw: str) -> tuple[int, int] | None:
    cleaned = raw.strip()
    if "-W" not in cleaned:
        return None
    try:
        year_part, week_part = cleaned.split("-W", 1)
        year_num = int(year_part)
        week_num = int(week_part)
        date.fromisocalendar(year_num, week_num, 1)
        return year_num, week_num
    except (ValueError, TypeError):
        return None


def _parse_year_month(raw: str) -> tuple[int, int] | None:
    cleaned = raw.strip()
    if "-" not in cleaned:
        return None
    try:
        year_part, month_part = cleaned.split("-", 1)
        year_num = int(year_part)
        month_num = int(month_part)
        if 1 <= month_num <= 12:
            return year_num, month_num
        return None
    except ValueError:
        return None


def _build_timeline_url(
    *,
    kinds: list[str],
    status: str,
    source: str,
    q: str,
    preset: str = "",
    from_str: str = "",
    to_str: str = "",
    week: str = "",
    month: str = "",
    year: str = "",
    conversation_id: str = "",
    container_tag: str = "",
) -> str:
    params: list[tuple[str, str]] = []
    for k in kinds:
        params.append(("kind", k))
    if status:
        params.append(("status", status))
    if source:
        params.append(("source", source))
    if q:
        params.append(("q", q))
    if conversation_id:
        params.append(("conversation_id", conversation_id))
    if container_tag:
        params.append(("container_tag", container_tag))
    if week:
        params.append(("week", week))
    elif month:
        params.append(("month", month))
    elif year:
        params.append(("year", year))
    elif preset and preset != "all":
        params.append(("preset", preset))
    if from_str and (preset == "custom" or (not week and not month and not year and not preset)):
        params.append(("from", from_str))
    if to_str and (preset == "custom" or (not week and not month and not year and not preset)):
        params.append(("to", to_str))
    encoded = urlencode(params)
    return f"/timeline?{encoded}" if encoded else "/timeline"


def get_timeline_data(
    db: Session,
    *,
    user_id: uuid.UUID,
    from_str: str = "",
    to_str: str = "",
    preset: str = "",
    week: str = "",
    month: str = "",
    year: str = "",
    kinds: list[str] | None = None,
    status: str = "",
    source: str = "",
    q: str = "",
    conversation_id: str = "",
    container_tag: str = "",
    selected: str = "",
    now: datetime | None = None,
) -> TimelinePageData:
    """Build Timeline browse tree, filtered day-grouped memories, and safe JSON drawer details."""
    current = now if now is not None else datetime.now(UTC)
    today = current.astimezone(UTC).date()

    valid_kinds = {k for k, _ in TIMELINE_KINDS}
    clean_kinds: list[str] = []
    for raw_k in kinds or []:
        norm = raw_k.strip().lower()
        if norm in valid_kinds and norm not in clean_kinds:
            clean_kinds.append(norm)

    valid_statuses = {st for st, _ in TIMELINE_STATUSES if st}
    clean_status = status.strip().lower()
    if clean_status not in valid_statuses:
        clean_status = ""

    valid_sources = {src for src, _ in TIMELINE_SOURCES if src}
    clean_source = source.strip().lower()
    if clean_source not in valid_sources:
        clean_source = ""

    clean_q = q.strip()
    clean_conv = conversation_id.strip()
    clean_container = container_tag.strip()

    # Build Year -> Month -> ISO Week date tree over all user memories (Rule T11).
    ts_rows = list(
        db.execute(
            select(Memory.created_at)
            .where(Memory.user_id == user_id)
            .order_by(Memory.created_at.desc())
        )
        .scalars()
        .all()
    )

    year_counts: dict[int, int] = {}
    month_counts: dict[tuple[int, int], int] = {}
    week_counts: dict[tuple[int, int, int, int], int] = {}
    for ts in ts_rows:
        dt_utc = (ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)).astimezone(UTC)
        d = dt_utc.date()
        iso_y, iso_w, _ = d.isocalendar()
        year_counts[d.year] = year_counts.get(d.year, 0) + 1
        month_counts[(d.year, d.month)] = month_counts.get((d.year, d.month), 0) + 1
        w_key = (d.year, d.month, iso_y, iso_w)
        week_counts[w_key] = week_counts.get(w_key, 0) + 1

    # Resolve date filter bounds.
    start_dt: datetime | None = None
    end_dt: datetime | None = None
    clean_week = week.strip()
    clean_month = month.strip()
    clean_year = year.strip()
    clean_preset = preset.strip().lower()
    clean_from = from_str.strip()
    clean_to = to_str.strip()

    parsed_week = _parse_iso_week(clean_week)
    parsed_month = _parse_year_month(clean_month)
    parsed_year: int | None = None
    if clean_year.isdigit() and len(clean_year) == 4:
        parsed_year = int(clean_year)

    range_label_suffix = ""
    if parsed_week is not None:
        iso_y, iso_w = parsed_week
        mon = date.fromisocalendar(iso_y, iso_w, 1)
        sun_next = mon + timedelta(days=7)
        start_dt = datetime.combine(mon, time.min, tzinfo=UTC)
        end_dt = datetime.combine(sun_next, time.min, tzinfo=UTC)
        clean_week = f"{iso_y}-W{iso_w:02d}"
        clean_month = ""
        clean_year = ""
        clean_preset = "all"
        range_label_suffix = f", Week {iso_w} {iso_y}"
    elif parsed_month is not None:
        y_num, m_num = parsed_month
        first_d = date(y_num, m_num, 1)
        last_day = calendar.monthrange(y_num, m_num)[1]
        end_d = date(y_num, m_num, last_day) + timedelta(days=1)
        start_dt = datetime.combine(first_d, time.min, tzinfo=UTC)
        end_dt = datetime.combine(end_d, time.min, tzinfo=UTC)
        clean_month = f"{y_num:04d}-{m_num:02d}"
        clean_week = ""
        clean_year = ""
        clean_preset = "all"
        range_label_suffix = f", {first_d.strftime('%B %Y')}"
    elif parsed_year is not None:
        start_dt = datetime.combine(date(parsed_year, 1, 1), time.min, tzinfo=UTC)
        end_dt = datetime.combine(date(parsed_year + 1, 1, 1), time.min, tzinfo=UTC)
        clean_year = f"{parsed_year:04d}"
        clean_week = ""
        clean_month = ""
        clean_preset = "all"
        range_label_suffix = f", {parsed_year}"
    else:
        clean_week = ""
        clean_month = ""
        clean_year = ""
        if clean_preset == "today":
            start_dt = datetime.combine(today, time.min, tzinfo=UTC)
            end_dt = datetime.combine(today + timedelta(days=1), time.min, tzinfo=UTC)
            range_label_suffix = ", Today"
        elif clean_preset == "week":
            iso_y, iso_w, _ = today.isocalendar()
            mon = date.fromisocalendar(iso_y, iso_w, 1)
            start_dt = datetime.combine(mon, time.min, tzinfo=UTC)
            end_dt = datetime.combine(mon + timedelta(days=7), time.min, tzinfo=UTC)
            range_label_suffix = ", This week"
        elif clean_preset == "month":
            first_d = date(today.year, today.month, 1)
            start_dt = datetime.combine(first_d, time.min, tzinfo=UTC)
            end_dt = datetime.combine(today + timedelta(days=1), time.min, tzinfo=UTC)
            range_label_suffix = f", {today.strftime('%B %Y')}"
        elif clean_preset == "3m":
            start_dt = datetime.combine(today - timedelta(days=90), time.min, tzinfo=UTC)
            end_dt = datetime.combine(today + timedelta(days=1), time.min, tzinfo=UTC)
            range_label_suffix = ", Last 3 months"
        elif clean_preset == "custom" or clean_from or clean_to:
            clean_preset = "custom"
            d_from = _parse_iso_date(clean_from)
            d_to = _parse_iso_date(clean_to)
            if d_from is not None:
                start_dt = datetime.combine(d_from, time.min, tzinfo=UTC)
                clean_from = d_from.isoformat()
            else:
                clean_from = ""
            if d_to is not None:
                end_dt = datetime.combine(d_to + timedelta(days=1), time.min, tzinfo=UTC)
                clean_to = d_to.isoformat()
            else:
                clean_to = ""
            if clean_from or clean_to:
                range_label_suffix = f", {clean_from or '...'} to {clean_to or '...'}"
        else:
            clean_preset = "all"

    # Build Timeline tree nodes with preserve-filters links.
    sorted_years = sorted(year_counts.keys(), reverse=True)
    selected_ym: tuple[int, int] | None = parsed_month
    if parsed_week is not None:
        selected_ym = (
            parsed_week[0],
            date.fromisocalendar(parsed_week[0], parsed_week[1], 1).month,
        )

    year_nodes: list[TimelineYearNode] = []
    for idx_y, y_val in enumerate(sorted_years):
        months_for_y = sorted(
            [m for (yr, m) in month_counts if yr == y_val],
            reverse=True,
        )
        month_nodes: list[TimelineMonthNode] = []
        for idx_m, m_val in enumerate(months_for_y):
            m_key = f"{y_val:04d}-{m_val:02d}"
            m_label = date(y_val, m_val, 1).strftime("%B")
            weeks_for_m = sorted(
                [
                    (iso_y, iso_w, cnt)
                    for (yr, mo, iso_y, iso_w), cnt in week_counts.items()
                    if yr == y_val and mo == m_val
                ],
                key=lambda item: (item[0], item[1]),
                reverse=True,
            )
            week_nodes: list[TimelineWeekNode] = []
            for iso_y, iso_w, w_cnt in weeks_for_m:
                week_str = f"{iso_y}-W{iso_w:02d}"
                mon = date.fromisocalendar(iso_y, iso_w, 1)
                sun = mon + timedelta(days=6)
                end_part = sun.strftime("%-d" if mon.month == sun.month else "%b %-d")
                w_label = f"Week {iso_w}: {mon.strftime('%b %-d')} to {end_part}"
                week_nodes.append(
                    TimelineWeekNode(
                        key=week_str,
                        label=w_label,
                        url=_build_timeline_url(
                            kinds=clean_kinds,
                            status=clean_status,
                            source=clean_source,
                            q=clean_q,
                            week=week_str,
                            conversation_id=clean_conv,
                            container_tag=clean_container,
                        ),
                        count=w_cnt,
                        is_selected=(clean_week == week_str),
                    )
                )

            m_expanded = (
                (selected_ym == (y_val, m_val))
                or (parsed_week is not None and any(wn.is_selected for wn in week_nodes))
                or (idx_y == 0 and idx_m == 0 and selected_ym is None and parsed_year is None)
            )
            month_nodes.append(
                TimelineMonthNode(
                    key=m_key,
                    label=m_label,
                    url=_build_timeline_url(
                        kinds=clean_kinds,
                        status=clean_status,
                        source=clean_source,
                        q=clean_q,
                        month=m_key,
                        conversation_id=clean_conv,
                        container_tag=clean_container,
                    ),
                    count=month_counts[(y_val, m_val)],
                    is_selected=(clean_month == m_key),
                    is_expanded=m_expanded,
                    weeks=week_nodes,
                )
            )

        y_expanded = (
            (parsed_year == y_val)
            or any(mn.is_selected or mn.is_expanded for mn in month_nodes)
            or idx_y == 0
        )
        year_nodes.append(
            TimelineYearNode(
                year=y_val,
                url=_build_timeline_url(
                    kinds=clean_kinds,
                    status=clean_status,
                    source=clean_source,
                    q=clean_q,
                    year=f"{y_val:04d}",
                    conversation_id=clean_conv,
                    container_tag=clean_container,
                ),
                count=year_counts[y_val],
                is_selected=(clean_year == f"{y_val:04d}"),
                is_expanded=y_expanded,
                months=month_nodes,
            )
        )

    # Filtered memory query scoped strictly by user_id (Rule T11).
    stmt = select(Memory).where(Memory.user_id == user_id)
    if clean_kinds:
        expanded_kinds: list[str] = []
        for k in clean_kinds:
            expanded_kinds.append(k)
            if k == "fact":
                expanded_kinds.extend(["stable", "recent"])
        stmt = stmt.where(Memory.kind.in_(expanded_kinds))
    if clean_status:
        stmt = stmt.where(Memory.status == clean_status)
    if clean_source:
        stmt = stmt.where(Memory.client_source == clean_source)
    if clean_conv:
        stmt = stmt.where(Memory.conversation_id == clean_conv)
    if clean_container:
        stmt = stmt.where(Memory.container_tag == clean_container)
    if clean_q:
        pattern = f"%{clean_q}%"
        stmt = stmt.where(
            or_(
                Memory.fact.ilike(pattern),
                Memory.attribute.ilike(pattern),
                Memory.subject.ilike(pattern),
                Memory.container_tag.ilike(pattern),
                Memory.conversation_id.ilike(pattern),
            )
        )
    if start_dt is not None:
        stmt = stmt.where(Memory.created_at >= start_dt)
    if end_dt is not None:
        stmt = stmt.where(Memory.created_at < end_dt)

    stmt = stmt.order_by(Memory.created_at.desc(), Memory.id.desc()).limit(200)
    rows = list(db.execute(stmt).scalars().all())
    history_map = service.get_supersession_history_for_memories(
        db,
        user_id=user_id,
        memory_ids=[row.id for row in rows],
    )

    by_day: dict[date, list[TimelineItemView]] = {}
    for row in rows:
        dt_utc = (
            row.created_at
            if row.created_at.tzinfo is not None
            else row.created_at.replace(tzinfo=UTC)
        ).astimezone(UTC)
        day_key = dt_utc.date()

        history_lines: list[str] = []
        for entry in history_map.get(row.id, []):
            entry_dt = (
                entry.superseded_at
                if entry.superseded_at.tzinfo is not None
                else entry.superseded_at.replace(tzinfo=UTC)
            ).astimezone(UTC)
            history_lines.append(f"{entry_dt.strftime('%b %-d')}: Replaced '{entry.fact}'")
        history_lines.append(
            f"{dt_utc.strftime('%b %-d, %H:%M')}: Saved ({format_status_label(row.status)})"
        )

        detail_payload = {
            "id": str(row.id),
            "fact": row.fact,
            "kind": row.kind,
            "kind_label": format_kind_label(row.kind),
            "status": row.status,
            "status_label": format_status_label(row.status),
            "captured": dt_utc.strftime("%b %-d, %H:%M"),
            "stated_timing": "",
            "attribute": row.attribute,
            "source_label": format_client_source_label(row.client_source),
            "trust": row.effective_trust,
            "conversation_id": row.conversation_id or "",
            "container_tag": row.container_tag,
            "evidence": "",
            "history": history_lines,
        }
        item_view = TimelineItemView(
            id=row.id,
            fact=row.fact,
            kind=row.kind,
            kind_label=format_kind_label(row.kind),
            attribute=row.attribute,
            status=row.status,
            status_label=format_status_label(row.status),
            client_source=row.client_source,
            client_label=format_client_source_label(row.client_source),
            conversation_id=row.conversation_id,
            time_label=dt_utc.strftime("%H:%M"),
            captured_label=dt_utc.strftime("%b %-d, %H:%M"),
            detail_json=json.dumps(detail_payload),
        )
        by_day.setdefault(day_key, []).append(item_view)

    day_groups = [
        TimelineDayGroup(
            header_label=f"{day_key.strftime('%a, %b %-d')} · {len(items)}",
            items=items,
        )
        for day_key, items in by_day.items()
    ]

    total_count = len(rows)
    noun = "memory" if total_count == 1 else "memories"
    summary_label = f"{total_count} {noun}{range_label_suffix}"

    kind_toggle_urls: dict[str, str] = {}
    for k_val, _ in TIMELINE_KINDS:
        if k_val in clean_kinds:
            next_kinds = [existing for existing in clean_kinds if existing != k_val]
        else:
            next_kinds = [*clean_kinds, k_val]
        kind_toggle_urls[k_val] = _build_timeline_url(
            kinds=next_kinds,
            status=clean_status,
            source=clean_source,
            q=clean_q,
            preset=clean_preset,
            from_str=clean_from,
            to_str=clean_to,
            week=clean_week,
            month=clean_month,
            year=clean_year,
            conversation_id=clean_conv,
            container_tag=clean_container,
        )

    reset_dates_url = _build_timeline_url(
        kinds=clean_kinds,
        status=clean_status,
        source=clean_source,
        q=clean_q,
        conversation_id=clean_conv,
        container_tag=clean_container,
    )

    has_active_filters = bool(
        clean_kinds
        or clean_status
        or clean_source
        or clean_q
        or clean_conv
        or clean_container
        or clean_week
        or clean_month
        or clean_year
        or (clean_preset and clean_preset != "all")
        or clean_from
        or clean_to
    )

    return TimelinePageData(
        years=year_nodes,
        day_groups=day_groups,
        total_count=total_count,
        summary_label=summary_label,
        selected_kinds=tuple(clean_kinds),
        selected_status=clean_status,
        selected_source=clean_source,
        selected_preset=clean_preset,
        from_str=clean_from,
        to_str=clean_to,
        selected_week=clean_week,
        selected_month=clean_month,
        selected_year=clean_year,
        q=clean_q,
        conversation_id=clean_conv,
        container_tag=clean_container,
        selected_memory_id=selected.strip(),
        has_active_filters=has_active_filters,
        kind_toggle_urls=kind_toggle_urls,
        reset_dates_url=reset_dates_url,
    )
