"""SQLAlchemy ORM models for Cairn."""

import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.config import EXPECTED_EMBED_DIM
from app.db import Base

CONTAINER_TAG_PATTERN = "^[A-Za-z0-9._:-]{1,64}$"
TRUST_LEVELS = ("low", "medium", "high")
KEY_KINDS = ("assistant", "app", "self_chat")
ORIGIN_TYPES = ("typed_by_user", "pasted", "tool_output")
CLIENT_SOURCES = ("claude_desktop", "claude_code", "export", "other")
INGEST_JOB_STATUSES = ("pending", "pending_extraction", "processing", "completed", "failed")
SOURCE_TYPES = (
    "user_message",
    "self_chat",
    "user_document",
    "assistant_inference",
    "tool_output",
    "web_page",
)
MEMORY_KINDS = ("stable", "recent", "fact", "preference", "decision", "project", "goal")
FACT_ATTRIBUTES = ("location", "employer", "school", "project", "preference", "goal", "other")
MEMORY_STATUSES = ("active", "quarantined", "superseded", "rejected")
MEMORY_EVENT_TYPES = (
    "created",
    "quarantined",
    "corroborated",
    "superseded",
    "approved",
    "rejected",
    "forgotten",
    "requeued",
    "job_failed",
)


def _in_check(column: str, values: tuple[str, ...]) -> str:
    """Build a PostgreSQL IN check expression from fixed string constants."""
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


class User(Base):
    """Authenticated user account identified by Google subject."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    google_sub: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    email: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    session_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("1"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class ApiKey(Base):
    """User-scoped API key with a fixed trust ceiling."""

    __tablename__ = "api_keys"
    __table_args__ = (
        CheckConstraint(_in_check("kind", KEY_KINDS), name="ck_api_keys_kind"),
        CheckConstraint(_in_check("max_trust", TRUST_LEVELS), name="ck_api_keys_max_trust"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    max_trust: Mapped[str] = mapped_column(Text, nullable=False)
    key_prefix: Mapped[str] = mapped_column(Text, nullable=False)
    key_hash: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RawInput(Base):
    """Submitted raw input payload and async extraction job state."""

    __tablename__ = "raw_inputs"
    __table_args__ = (
        CheckConstraint(
            f"container_tag ~ '{CONTAINER_TAG_PATTERN}'",
            name="ck_raw_inputs_container_tag",
        ),
        CheckConstraint(
            _in_check("declared_source", SOURCE_TYPES),
            name="ck_raw_inputs_declared_source",
        ),
        CheckConstraint(
            _in_check("origin", ORIGIN_TYPES),
            name="ck_raw_inputs_origin",
        ),
        CheckConstraint(
            _in_check("client_source", CLIENT_SOURCES),
            name="ck_raw_inputs_client_source",
        ),
        CheckConstraint(
            _in_check("status", INGEST_JOB_STATUSES),
            name="ck_raw_inputs_status",
        ),
        Index(
            "uq_raw_inputs_key_source_key",
            "key_id",
            "source_key",
            unique=True,
            postgresql_where=text("key_id IS NOT NULL AND source_key IS NOT NULL"),
        ),
        Index("ix_raw_inputs_queue", "status", "next_attempt_at"),
        Index("ix_raw_inputs_status_locked_at", "status", "locked_at"),
        Index("ix_raw_inputs_key_created", "key_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    container_tag: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    declared_source: Mapped[str] = mapped_column(Text, nullable=False)
    origin: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'typed_by_user'"),
    )
    client_source: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'other'"),
    )
    conversation_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    message_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    explicit_intent: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'completed'"),
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    locked_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    extraction_counts: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB,
        nullable=True,
    )
    key_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("api_keys.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class Memory(Base):
    """Extracted memory fact with embedding, full-text vector, and trust metadata."""

    __tablename__ = "memories"
    __table_args__ = (
        CheckConstraint(
            f"container_tag ~ '{CONTAINER_TAG_PATTERN}'",
            name="ck_memories_container_tag",
        ),
        CheckConstraint(
            "char_length(fact) >= 1 AND char_length(fact) <= 300",
            name="ck_memories_fact_length",
        ),
        CheckConstraint(_in_check("kind", MEMORY_KINDS), name="ck_memories_kind"),
        CheckConstraint(_in_check("attribute", FACT_ATTRIBUTES), name="ck_memories_attribute"),
        CheckConstraint(_in_check("source", SOURCE_TYPES), name="ck_memories_source"),
        CheckConstraint(
            _in_check("client_source", CLIENT_SOURCES), name="ck_memories_client_source"
        ),
        CheckConstraint(
            _in_check("declared_trust", TRUST_LEVELS), name="ck_memories_declared_trust"
        ),
        CheckConstraint(
            _in_check("effective_trust", TRUST_LEVELS),
            name="ck_memories_effective_trust",
        ),
        CheckConstraint(_in_check("status", MEMORY_STATUSES), name="ck_memories_status"),
        Index("ix_memories_user_container_status", "user_id", "container_tag", "status"),
        Index(
            "ix_memories_user_container_attr",
            "user_id",
            "container_tag",
            "status",
            "subject",
            "attribute",
        ),
        Index(
            "ix_memories_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_memories_tsv_gin", "tsv", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    container_tag: Mapped[str] = mapped_column(Text, nullable=False)
    fact: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    attribute: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'other'"),
    )
    subject: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'user'"),
    )
    confidence: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        server_default=text("1.0"),
    )
    sensitive: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    embedding: Mapped[list[float]] = mapped_column(Vector(EXPECTED_EMBED_DIM), nullable=False)
    tsv: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('english', fact)", persisted=True),
        nullable=False,
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    client_source: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'other'"),
    )
    conversation_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    message_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    declared_trust: Mapped[str] = mapped_column(Text, nullable=False)
    effective_trust: Mapped[str] = mapped_column(Text, nullable=False)
    is_instruction: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    superseded_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("memories.id", ondelete="SET NULL"),
        nullable=True,
    )
    corroboration_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    raw_input_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("raw_inputs.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_by_key_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("api_keys.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
        onupdate=func.now(),
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by_user: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )


class MemoryEvent(Base):
    """Audit event log for memory lifecycle transitions without storing fact content."""

    __tablename__ = "memory_events"
    __table_args__ = (
        CheckConstraint(_in_check("event", MEMORY_EVENT_TYPES), name="ck_memory_events_event"),
        Index("ix_memory_events_user_memory", "user_id", "memory_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    memory_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("memories.id", ondelete="SET NULL"),
        nullable=True,
    )
    event: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class RateLimitBucket(Base):
    """Per-key, per-minute counter shared across worker processes."""

    __tablename__ = "rate_limit_buckets"

    key_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("api_keys.id", ondelete="CASCADE"),
        primary_key=True,
    )
    window_minute: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("1"),
    )
