"""Pydantic v2 request, response, and service schemas for memory write and read operations."""

import re
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.errors import TooLargeError
from app.memory.policy import (
    ClientSource,
    MemoryStatus,
    OriginType,
    SourceType,
    TrustLevel,
)
from app.models import CONTAINER_TAG_PATTERN
from app.providers.base import FactAttribute, FactKind

CONTAINER_TAG_RE = re.compile(CONTAINER_TAG_PATTERN)
MAX_CONTENT_CHARS = 20_000
MAX_QUERY_CHARS = 2_000
MAX_FACT_CHARS = 300
MAX_FACTS_PER_ADD = 20
MAX_JUDGE_CALLS_PER_ADD = 25
MAX_CHUNK_CHARS = 4_000
MAX_SEARCH_LIMIT = 50
DEFAULT_SEARCH_LIMIT = 10
DEFAULT_LIST_LIMIT = 20
MAX_LIST_LIMIT = 100
PROFILE_ITEM_LIMIT = 20
PROFILE_DYNAMIC_DAYS = 30
MAX_INGEST_BATCH_SIZE = 20


def _validate_container_tag_value(value: str) -> str:
    """Validate container_tag against the 1..64 allowed character pattern."""
    if CONTAINER_TAG_RE.fullmatch(value) is None:
        raise ValueError(f"container_tag must match {CONTAINER_TAG_PATTERN}")
    return value


class AddMemoryRequest(BaseModel):
    """Caller payload for adding raw text into a user's memory container."""

    # Do not set max_length here so > MAX_CONTENT_CHARS payloads reach the service for HTTP 413.
    content: str = Field(min_length=1)
    source: SourceType
    container_tag: str = Field(default="default")

    @field_validator("content")
    @classmethod
    def validate_content_not_blank(cls, value: str) -> str:
        """Reject whitespace-only content without echoing caller text."""
        if not value.strip():
            raise ValueError("content must not be empty or whitespace only.")
        return value

    @field_validator("container_tag")
    @classmethod
    def validate_container_tag(cls, value: str) -> str:
        """Validate container_tag against the 1..64 allowed character pattern."""
        return _validate_container_tag_value(value)


class IngestRequest(BaseModel):
    """Caller payload for async raw message ingestion (Section 6.4, 6.5, 8.1)."""

    text: str = Field(min_length=1)
    origin: OriginType = "typed_by_user"
    source: ClientSource = "other"
    conversation_id: str | None = None
    message_id: str | None = None
    source_key: str | None = None
    container_tag: str = Field(default="default")
    explicit_intent: bool = False

    @field_validator("text")
    @classmethod
    def validate_text_not_blank(cls, value: str) -> str:
        """Reject whitespace-only text without echoing caller text."""
        if not value.strip():
            raise ValueError("text must not be empty or whitespace only.")
        return value

    @field_validator("container_tag")
    @classmethod
    def validate_container_tag(cls, value: str) -> str:
        """Validate container_tag against the 1..64 allowed character pattern."""
        return _validate_container_tag_value(value)


class IngestBatchRequest(BaseModel):
    """Batch ingest payload of up to 20 messages (used by export backfill)."""

    items: list[IngestRequest] = Field(min_length=1, max_length=MAX_INGEST_BATCH_SIZE)


class IngestJobAcceptedResult(BaseModel):
    """HTTP 202 response for an accepted async ingest job without extracted content."""

    job_id: uuid.UUID
    status: str
    deduplicated: bool = False


class IngestBatchAcceptedResult(BaseModel):
    """HTTP 202 response for a batch of accepted async ingest jobs."""

    jobs: list[IngestJobAcceptedResult]


class IngestJobStatusResult(BaseModel):
    """Status snapshot for an async ingest job without leaking raw or fact text."""

    job_id: uuid.UUID
    status: str
    attempts: int
    last_error: str | None = None
    created_at: datetime
    processed_at: datetime | None = None
    counts: dict[str, Any] | None = None


class CreatedMemoryItem(BaseModel):
    """Summary of a newly created or quarantined memory fact returned by add_memory."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    fact: str
    kind: FactKind
    attribute: FactAttribute = "other"
    subject: str = "user"
    confidence: float = 1.0
    sensitive: bool = False
    status: MemoryStatus
    effective_trust: TrustLevel
    source: SourceType
    client_source: ClientSource = "other"
    conversation_id: str | None = None
    is_instruction: bool = False


class AddCounts(BaseModel):
    """Outcome counters for facts processed during a single add_memory/ingest call."""

    active: int = 0
    quarantined: int = 0
    duplicates: int = 0
    dropped: int = 0
    ungrounded_dropped: int = 0
    quarantine_dropped: int = 0
    judge_skipped: int = 0


class AddMemoryResult(BaseModel):
    """Result payload returned after ingesting raw input and persisting extracted facts."""

    raw_input_id: uuid.UUID
    memories: list[CreatedMemoryItem]
    counts: AddCounts
    truncated: bool = False


class MemoryEventItem(BaseModel):
    """Serialized memory lifecycle audit event without fact content."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    memory_id: uuid.UUID | None
    event: str
    actor: str
    detail: dict[str, Any]
    created_at: datetime


class SearchRequest(BaseModel):
    """Caller payload for hybrid semantic + full-text memory search."""

    q: str = Field(min_length=1)
    container_tag: str = Field(default="default")
    limit: int = Field(default=DEFAULT_SEARCH_LIMIT, ge=1, le=MAX_SEARCH_LIMIT)
    include_unverified: bool = False

    @field_validator("q")
    @classmethod
    def validate_q(cls, value: str) -> str:
        """Reject blank or oversized search queries without echoing caller text."""
        if not value.strip():
            raise ValueError("q must not be empty or whitespace only.")
        if len(value) > MAX_QUERY_CHARS:
            raise TooLargeError(f"Query exceeds the {MAX_QUERY_CHARS}-character limit.")
        return value

    @field_validator("container_tag")
    @classmethod
    def validate_container_tag(cls, value: str) -> str:
        """Validate container_tag against the 1..64 allowed character pattern."""
        return _validate_container_tag_value(value)


class SearchWhy(BaseModel):
    """Per-result scoring breakdown for hybrid RRF, trust, and recency ranking."""

    vector_rank: int | None
    keyword_rank: int | None
    rrf: float
    trust_weight: float
    recency_factor: float
    final: float


class SearchMemoryItem(BaseModel):
    """Single ranked memory item returned from hybrid search."""

    id: uuid.UUID
    fact: str
    kind: FactKind
    attribute: FactAttribute = "other"
    source: SourceType
    client_source: ClientSource = "other"
    conversation_id: str | None = None
    trust: TrustLevel
    status: MemoryStatus
    unverified: bool
    is_instruction: bool = False
    created_at: datetime
    score: float
    why: SearchWhy


class SearchResult(BaseModel):
    """Response payload for memory search queries."""

    memories: list[SearchMemoryItem]


class ProfileMemoryItem(BaseModel):
    """Active memory item included in a user's static or dynamic profile."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    fact: str
    kind: FactKind
    attribute: FactAttribute = "other"
    source: SourceType
    client_source: ClientSource = "other"
    conversation_id: str | None = None
    trust: TrustLevel
    status: MemoryStatus
    is_instruction: bool = False
    created_at: datetime


class ProfileResult(BaseModel):
    """Static (stable) and dynamic (recent) user profile memory slices."""

    static: list[ProfileMemoryItem]
    dynamic: list[ProfileMemoryItem]


class MemoryListItem(BaseModel):
    """Serialized memory item returned by list and detail endpoints with T9 labelling."""

    id: uuid.UUID
    fact: str
    kind: FactKind
    attribute: FactAttribute = "other"
    subject: str = "user"
    confidence: float = 1.0
    sensitive: bool = False
    source: SourceType
    client_source: ClientSource = "other"
    conversation_id: str | None = None
    trust: TrustLevel
    status: MemoryStatus
    unverified: bool
    is_instruction: bool = False
    corroboration_count: int = 0
    superseded_by: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime


class MemoryListResult(BaseModel):
    """Cursor-paginated list of user-scoped memories."""

    memories: list[MemoryListItem]
    next_cursor: str | None = None


class MemoryDetailResult(BaseModel):
    """Single memory record paired with its content-free audit event history."""

    memory: MemoryListItem
    events: list[MemoryEventItem]
