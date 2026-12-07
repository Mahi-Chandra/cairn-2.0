"""Hybrid semantic (pgvector) + full-text (tsvector) search and RRF ranking."""

import math
import uuid
from datetime import UTC, datetime
from typing import cast

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.errors import InvalidRequestError, TooLargeError
from app.memory.policy import ClientSource, MemoryStatus, SourceType, TrustLevel
from app.memory.schemas import (
    CONTAINER_TAG_RE,
    DEFAULT_SEARCH_LIMIT,
    MAX_QUERY_CHARS,
    MAX_SEARCH_LIMIT,
    SearchMemoryItem,
    SearchResult,
    SearchWhy,
)
from app.models import Memory
from app.providers.base import ExtractionFailedError, FactAttribute, FactKind, LLMProvider

RRF_K = 60
CANDIDATE_POOL_SIZE = 50
RECENCY_HALFLIFE_DAYS = 180.0
MIN_RECENCY_FACTOR = 0.5
TRUST_WEIGHTS: dict[TrustLevel, float] = {
    "high": 1.0,
    "medium": 0.9,
    "low": 0.6,
}


def _validate_search_inputs(q: str, container_tag: str, limit: int) -> None:
    """Validate search inputs without echoing query text (Rule T10)."""
    if not q or not q.strip():
        raise InvalidRequestError("q must not be empty or whitespace only.")
    if len(q) > MAX_QUERY_CHARS:
        raise TooLargeError(f"Query exceeds the {MAX_QUERY_CHARS}-character limit.")
    if CONTAINER_TAG_RE.fullmatch(container_tag) is None:
        raise InvalidRequestError("Invalid container_tag.")
    if isinstance(limit, bool) or limit < 1 or limit > MAX_SEARCH_LIMIT:
        raise InvalidRequestError(f"limit must be between 1 and {MAX_SEARCH_LIMIT}.")


def _ensure_utc(value: datetime) -> datetime:
    """Normalize a datetime to UTC-aware for safe age arithmetic."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def search_memories(
    db: Session,
    *,
    provider: LLMProvider,
    user_id: uuid.UUID,
    q: str,
    container_tag: str = "default",
    limit: int = DEFAULT_SEARCH_LIMIT,
    include_unverified: bool = False,
    now: datetime | None = None,
) -> SearchResult:
    """Execute user-scoped hybrid vector + full-text search with RRF, trust, and recency."""
    _validate_search_inputs(q, container_tag, limit)

    allowed_statuses: tuple[MemoryStatus, ...] = (
        ("active", "quarantined") if include_unverified else ("active",)
    )

    embeddings = provider.embed([q], task="search_query")
    if not embeddings:
        raise ExtractionFailedError("Embedding provider returned no vectors.")
    query_vec = embeddings[0]

    # Ensure pgvector HNSW filtered scans do not drop same-user matches when other users
    # dominate global nearest neighbors (Rule T11).
    db.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))

    # Keep ORDER BY strictly on cosine distance so PostgreSQL selects the HNSW index;
    # deterministic tie-breaking by Memory.id is applied in Python during RRF merge.
    vector_stmt = (
        select(Memory)
        .where(
            Memory.user_id == user_id,
            Memory.container_tag == container_tag,
            Memory.status.in_(allowed_statuses),
        )
        .order_by(Memory.embedding.cosine_distance(query_vec).asc())
        .limit(CANDIDATE_POOL_SIZE)
    )
    vector_candidates = list(db.execute(vector_stmt).scalars().all())

    tsq = func.websearch_to_tsquery("english", q)
    keyword_stmt = (
        select(Memory)
        .where(
            Memory.user_id == user_id,
            Memory.container_tag == container_tag,
            Memory.status.in_(allowed_statuses),
            Memory.tsv.op("@@")(tsq),
        )
        .order_by(func.ts_rank_cd(Memory.tsv, tsq).desc(), Memory.id.asc())
        .limit(CANDIDATE_POOL_SIZE)
    )
    keyword_candidates = list(db.execute(keyword_stmt).scalars().all())

    vector_ranks: dict[uuid.UUID, int] = {
        mem.id: rank for rank, mem in enumerate(vector_candidates, start=1)
    }
    keyword_ranks: dict[uuid.UUID, int] = {
        mem.id: rank for rank, mem in enumerate(keyword_candidates, start=1)
    }

    candidates_by_id: dict[uuid.UUID, Memory] = {}
    for mem in vector_candidates:
        candidates_by_id[mem.id] = mem
    for mem in keyword_candidates:
        candidates_by_id.setdefault(mem.id, mem)

    current_time = _ensure_utc(now if now is not None else datetime.now(UTC))

    scored: list[tuple[tuple[float, datetime, str], SearchMemoryItem]] = []
    for mem_id, mem in candidates_by_id.items():
        v_rank = vector_ranks.get(mem_id)
        k_rank = keyword_ranks.get(mem_id)
        rrf = (1.0 / (RRF_K + v_rank) if v_rank is not None else 0.0) + (
            1.0 / (RRF_K + k_rank) if k_rank is not None else 0.0
        )

        trust_level = cast(TrustLevel, mem.effective_trust)
        trust_weight = TRUST_WEIGHTS[trust_level]
        created_at_utc = _ensure_utc(mem.created_at)
        age_days = max(0.0, (current_time - created_at_utc).total_seconds() / 86400.0)
        recency_factor = max(MIN_RECENCY_FACTOR, math.exp(-age_days / RECENCY_HALFLIFE_DAYS))
        final = rrf * trust_weight * recency_factor

        item = SearchMemoryItem(
            id=mem.id,
            fact=mem.fact,
            kind=cast(FactKind, mem.kind),
            attribute=cast(FactAttribute, mem.attribute),
            source=cast(SourceType, mem.source),
            client_source=cast(ClientSource, mem.client_source),
            conversation_id=mem.conversation_id,
            trust=trust_level,
            status=cast(MemoryStatus, mem.status),
            unverified=(mem.status == "quarantined"),
            is_instruction=mem.is_instruction,
            created_at=mem.created_at,
            score=final,
            why=SearchWhy(
                vector_rank=v_rank,
                keyword_rank=k_rank,
                rrf=rrf,
                trust_weight=trust_weight,
                recency_factor=recency_factor,
                final=final,
            ),
        )
        scored.append(((final, created_at_utc, str(mem.id)), item))

    scored.sort(key=lambda entry: entry[0], reverse=True)
    return SearchResult(memories=[item for _, item in scored[:limit]])
