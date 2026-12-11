"""Read-only SQLAlchemy queries supporting the Stitch console display routes (Rule T11)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_provider_health_names, get_settings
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
