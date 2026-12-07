"""Version 1 REST API routes delegating all business logic to memory.service."""

import uuid

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.auth.keys import Principal
from app.deps import get_db, get_llm_provider, get_principal
from app.memory import service
from app.memory.schemas import (
    DEFAULT_LIST_LIMIT,
    AddMemoryRequest,
    AddMemoryResult,
    IngestBatchAcceptedResult,
    IngestBatchRequest,
    IngestJobAcceptedResult,
    IngestJobStatusResult,
    IngestRequest,
    MemoryDetailResult,
    MemoryListResult,
    ProfileResult,
    SearchRequest,
    SearchResult,
)
from app.providers.base import LLMProvider

router = APIRouter(prefix="/v1", tags=["v1"])


@router.post("/ingest", status_code=202, response_model=IngestJobAcceptedResult)
def ingest_route(
    payload: IngestRequest,
    db: Session = Depends(get_db),  # noqa: B008
    principal: Principal = Depends(get_principal),  # noqa: B008
) -> IngestJobAcceptedResult:
    """Validate, persist raw message in async queue, and return 202 with job ID."""
    return service.enqueue_ingest(
        db,
        principal=principal,
        text_value=payload.text,
        origin=payload.origin,
        client_source=payload.source,
        conversation_id=payload.conversation_id,
        message_id=payload.message_id,
        source_key=payload.source_key,
        container_tag=payload.container_tag,
        explicit_intent=payload.explicit_intent,
    )


@router.post("/ingest/batch", status_code=202, response_model=IngestBatchAcceptedResult)
def ingest_batch_route(
    payload: IngestBatchRequest,
    db: Session = Depends(get_db),  # noqa: B008
    principal: Principal = Depends(get_principal),  # noqa: B008
) -> IngestBatchAcceptedResult:
    """Enqueue up to 20 raw messages for async extraction (used by export backfill)."""
    return service.enqueue_ingest_batch(
        db,
        principal=principal,
        items=payload.items,
    )


@router.get("/ingest/{job_id}", status_code=200, response_model=IngestJobStatusResult)
def ingest_status_route(
    job_id: uuid.UUID,
    db: Session = Depends(get_db),  # noqa: B008
    principal: Principal = Depends(get_principal),  # noqa: B008
) -> IngestJobStatusResult:
    """Return user-scoped ingest job status without leaking fact or raw text."""
    return service.get_ingest_job_status(
        db,
        user_id=principal.user_id,
        job_id=job_id,
    )


@router.post("/memories", status_code=201, response_model=AddMemoryResult)
def create_memories_route(
    payload: AddMemoryRequest,
    db: Session = Depends(get_db),  # noqa: B008
    principal: Principal = Depends(get_principal),  # noqa: B008
    provider: LLMProvider = Depends(get_llm_provider),  # noqa: B008
) -> AddMemoryResult:
    """Extract and store factual memories synchronously from caller-supplied text."""
    return service.add_memories(
        db,
        principal=principal,
        provider=provider,
        content=payload.content,
        source=payload.source,
        container_tag=payload.container_tag,
    )


@router.post("/search", status_code=200, response_model=SearchResult)
def search_memories_route(
    payload: SearchRequest,
    db: Session = Depends(get_db),  # noqa: B008
    principal: Principal = Depends(get_principal),  # noqa: B008
    provider: LLMProvider = Depends(get_llm_provider),  # noqa: B008
) -> SearchResult:
    """Execute user-scoped hybrid semantic + full-text memory search."""
    return service.search_memories(
        db,
        principal=principal,
        provider=provider,
        q=payload.q,
        container_tag=payload.container_tag,
        limit=payload.limit,
        include_unverified=payload.include_unverified,
    )


@router.get("/profile", status_code=200, response_model=ProfileResult)
def get_profile_route(
    container_tag: str = Query(default="default"),
    db: Session = Depends(get_db),  # noqa: B008
    principal: Principal = Depends(get_principal),  # noqa: B008
) -> ProfileResult:
    """Return active static and recent (30d) profile memories for the caller's user."""
    return service.get_profile(
        db,
        user_id=principal.user_id,
        container_tag=container_tag,
    )


@router.get("/memories", status_code=200, response_model=MemoryListResult)
def list_memories_route(
    container_tag: str = Query(default="default"),
    status: str = Query(default="active"),
    limit: int = Query(default=DEFAULT_LIST_LIMIT),
    cursor: str | None = Query(default=None),
    db: Session = Depends(get_db),  # noqa: B008
    principal: Principal = Depends(get_principal),  # noqa: B008
) -> MemoryListResult:
    """List user/container/status-scoped memories with keyset cursor pagination."""
    return service.list_memories(
        db,
        user_id=principal.user_id,
        container_tag=container_tag,
        status=status,
        limit=limit,
        cursor=cursor,
        key_kind=principal.key_kind,
    )


@router.get("/memories/{memory_id}", status_code=200, response_model=MemoryDetailResult)
def get_memory_detail_route(
    memory_id: uuid.UUID,
    db: Session = Depends(get_db),  # noqa: B008
    principal: Principal = Depends(get_principal),  # noqa: B008
) -> MemoryDetailResult:
    """Return a single user-owned memory and its content-free audit event history."""
    return service.get_memory_detail(
        db,
        user_id=principal.user_id,
        memory_id=memory_id,
        key_kind=principal.key_kind,
    )


@router.delete("/memories/{memory_id}", status_code=204)
def delete_memory_route(
    memory_id: uuid.UUID,
    db: Session = Depends(get_db),  # noqa: B008
    principal: Principal = Depends(get_principal),  # noqa: B008
) -> Response:
    """Hard-delete a user-owned memory if permitted by the API key's trust ceiling."""
    service.forget_as_key(
        db,
        principal=principal,
        memory_id=memory_id,
    )
    return Response(status_code=204)
