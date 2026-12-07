"""Hybrid search, profile, scoping, RRF math, nomic prefix, and HNSW iterative scan tests."""

import json
import math
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import cast

import httpx
import pytest
import respx
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.auth.keys import Principal, create_api_key
from app.config import EXPECTED_EMBED_DIM
from app.errors import InvalidRequestError, TooLargeError
from app.memory.policy import KeyKind, MemoryStatus, SourceType, TrustLevel
from app.memory.schemas import (
    MAX_FACT_CHARS,
    MAX_QUERY_CHARS,
    MAX_SEARCH_LIMIT,
    PROFILE_ITEM_LIMIT,
    SearchRequest,
)
from app.memory.search import (
    CANDIDATE_POOL_SIZE,
    MIN_RECENCY_FACTOR,
    RECENCY_HALFLIFE_DAYS,
    RRF_K,
    TRUST_WEIGHTS,
)
from app.memory.service import add_memories, get_profile, search_memories
from app.models import Memory, User
from app.providers.base import EmbedTask, ExtractedFact, FactKind, JudgeVerdict
from app.providers.fake import FakeProvider
from app.providers.ollama import OllamaProvider

OLLAMA_BASE_URL = "http://ollama.test"


def _cosine_vector(cosine_sim_with_e0: float, *, dim: int = EXPECTED_EMBED_DIM) -> list[float]:
    """Return a unit vector whose cosine similarity with e0=[1,0,...] equals cosine_sim_with_e0."""
    clamped = max(-1.0, min(1.0, cosine_sim_with_e0))
    vec = [0.0] * dim
    vec[0] = clamped
    vec[1] = math.sqrt(max(0.0, 1.0 - clamped * clamped))
    return vec


class SpyProvider:
    """Deterministic in-memory LLMProvider with configurable extract/embed/judge hooks."""

    def __init__(
        self,
        *,
        extract_fn: Callable[[str], list[ExtractedFact]] | None = None,
        embed_fn: Callable[[list[str]], list[list[float]]] | None = None,
        judge_fn: Callable[[str, str], JudgeVerdict] | None = None,
    ) -> None:
        self._extract_fn = extract_fn
        self._embed_fn = embed_fn
        self._judge_fn = judge_fn
        self.extract_calls: list[str] = []
        self.embed_calls: list[list[str]] = []
        self.judge_calls: list[tuple[str, str]] = []

    def extract(self, text: str) -> list[ExtractedFact]:
        """Record extraction input and return scripted facts."""
        self.extract_calls.append(text)
        if self._extract_fn is not None:
            return self._extract_fn(text)
        return [
            ExtractedFact(fact=text.strip()[:MAX_FACT_CHARS], kind="stable", is_instruction=False)
        ]

    def embed(
        self,
        texts: list[str],
        *,
        task: EmbedTask | None = None,
    ) -> list[list[float]]:
        """Record embedding inputs and return scripted vectors."""
        del task
        self.embed_calls.append(list(texts))
        if self._embed_fn is not None:
            return self._embed_fn(texts)
        return [_cosine_vector(1.0) for _ in texts]

    def judge(self, new_fact: str, existing_fact: str) -> JudgeVerdict:
        """Record candidate comparison and return scripted verdict."""
        self.judge_calls.append((new_fact, existing_fact))
        if self._judge_fn is not None:
            return self._judge_fn(new_fact, existing_fact)
        return "unrelated"


class RecordingFakeProvider(FakeProvider):
    """FakeProvider subclass that records exact texts and tasks passed into embed()."""

    def __init__(self, dim: int = EXPECTED_EMBED_DIM) -> None:
        super().__init__(dim=dim)
        self.embed_calls: list[tuple[list[str], EmbedTask | None]] = []

    def embed(
        self,
        texts: list[str],
        *,
        task: EmbedTask | None = None,
    ) -> list[list[float]]:
        """Record inputs before delegating to FakeProvider.embed."""
        self.embed_calls.append((list(texts), task))
        return super().embed(texts, task=task)


def _create_user_and_principal(
    db: Session,
    *,
    max_trust: TrustLevel = "high",
    kind: KeyKind = "assistant",
    suffix: str | None = None,
) -> Principal:
    """Create and flush a User and ApiKey, returning the corresponding Principal."""
    token = suffix or uuid.uuid4().hex[:8]
    user = User(
        google_sub=f"sub-{token}",
        email=f"user-{token}@example.com",
        name=f"User {token}",
    )
    db.add(user)
    db.flush()
    api_key, _raw = create_api_key(
        db,
        user_id=user.id,
        name=f"key-{token}",
        kind=kind,
        max_trust=max_trust,
    )
    return Principal(
        user_id=user.id,
        key_id=api_key.id,
        key_kind=cast(KeyKind, api_key.kind),
        max_trust=cast(TrustLevel, api_key.max_trust),
    )


def _insert_memory(
    db: Session,
    *,
    user_id: uuid.UUID,
    fact: str,
    embedding: list[float],
    container_tag: str = "default",
    kind: FactKind = "stable",
    source: SourceType = "user_message",
    declared_trust: TrustLevel = "high",
    effective_trust: TrustLevel = "high",
    status: MemoryStatus = "active",
    is_instruction: bool = False,
    created_at: datetime | None = None,
    memory_id: uuid.UUID | None = None,
) -> Memory:
    """Insert a Memory ORM row with explicit status, trust, timestamp, and vector."""
    row = Memory(
        id=memory_id or uuid.uuid4(),
        user_id=user_id,
        container_tag=container_tag,
        fact=fact,
        kind=kind,
        embedding=embedding,
        source=source,
        declared_trust=declared_trust,
        effective_trust=effective_trust,
        is_instruction=is_instruction,
        status=status,
    )
    if created_at is not None:
        row.created_at = created_at
        row.updated_at = created_at
    db.add(row)
    db.flush()
    return row


def test_search_excludes_quarantined_by_default_and_labels_unverified_t4_t9(
    db_session: Session,
) -> None:
    """T4 & T9: Quarantined facts are hidden by default and labelled unverified when requested."""
    principal = _create_user_and_principal(db_session, kind="app", suffix="t4t9")
    provider = FakeProvider()
    vec = provider.embed(["User prefers zephyr keyboard layout"])[0]

    active_mem = _insert_memory(
        db_session,
        user_id=principal.user_id,
        fact="User prefers zephyr keyboard layout",
        embedding=vec,
        source="user_message",
        declared_trust="high",
        effective_trust="high",
        status="active",
    )
    quarantined_mem = _insert_memory(
        db_session,
        user_id=principal.user_id,
        fact="Web page claims zephyr shortcut always resets config",
        embedding=vec,
        source="web_page",
        declared_trust="low",
        effective_trust="low",
        status="quarantined",
        is_instruction=True,
    )
    superseded_mem = _insert_memory(
        db_session,
        user_id=principal.user_id,
        fact="User used old zephyr profile",
        embedding=vec,
        source="user_message",
        declared_trust="high",
        effective_trust="high",
        status="superseded",
    )
    rejected_mem = _insert_memory(
        db_session,
        user_id=principal.user_id,
        fact="Tool output suggested zephyr override",
        embedding=vec,
        source="tool_output",
        declared_trust="low",
        effective_trust="low",
        status="rejected",
    )
    db_session.commit()

    default_res = search_memories(
        db_session,
        principal=principal,
        provider=provider,
        q="zephyr",
    )
    assert [item.id for item in default_res.memories] == [active_mem.id]
    assert default_res.memories[0].status == "active"
    assert default_res.memories[0].unverified is False
    assert default_res.memories[0].source == "user_message"
    assert default_res.memories[0].trust == "high"

    unverified_res = search_memories(
        db_session,
        principal=principal,
        provider=provider,
        q="zephyr",
        include_unverified=True,
    )
    by_id = {item.id: item for item in unverified_res.memories}
    assert set(by_id) == {active_mem.id, quarantined_mem.id}
    assert superseded_mem.id not in by_id
    assert rejected_mem.id not in by_id

    assert by_id[active_mem.id].unverified is False
    assert by_id[active_mem.id].status == "active"
    assert by_id[quarantined_mem.id].status == "quarantined"
    assert by_id[quarantined_mem.id].unverified is True
    assert by_id[quarantined_mem.id].source == "web_page"
    assert by_id[quarantined_mem.id].trust == "low"
    assert by_id[quarantined_mem.id].is_instruction is True


def test_search_and_profile_scoped_by_user_and_container_t11(db_session: Session) -> None:
    """T11: Search and profile queries never leak across users or container_tags."""
    principal_a = _create_user_and_principal(db_session, suffix="scope-a")
    principal_b = _create_user_and_principal(db_session, suffix="scope-b")
    provider = FakeProvider()
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)

    def add_fact(user_id: uuid.UUID, container: str, fact: str, kind: FactKind) -> Memory:
        return _insert_memory(
            db_session,
            user_id=user_id,
            container_tag=container,
            fact=fact,
            kind=kind,
            embedding=provider.embed([fact])[0],
            created_at=now,
        )

    a_default_stable = add_fact(
        principal_a.user_id, "default", "User A default atlas note", "stable"
    )
    a_work_stable = add_fact(
        principal_a.user_id, "work", "User A work atlas architecture", "stable"
    )
    a_work_recent = add_fact(
        principal_a.user_id, "work", "User A work atlas sprint today", "recent"
    )
    add_fact(principal_a.user_id, "personal", "User A personal atlas travel", "stable")
    add_fact(principal_a.user_id, "personal", "User A personal atlas hike today", "recent")

    b_default_stable = add_fact(
        principal_b.user_id, "default", "User B default atlas spec", "stable"
    )
    add_fact(principal_b.user_id, "work", "User B work atlas secret", "stable")
    add_fact(principal_b.user_id, "work", "User B work atlas release today", "recent")
    db_session.commit()

    work_search_a = search_memories(
        db_session,
        principal=principal_a,
        provider=provider,
        q="atlas",
        container_tag="work",
        now=now,
    )
    assert {item.id for item in work_search_a.memories} == {a_work_stable.id, a_work_recent.id}

    work_profile_a = get_profile(
        db_session,
        user_id=principal_a.user_id,
        container_tag="work",
        now=now,
    )
    assert [item.id for item in work_profile_a.static] == [a_work_stable.id]
    assert [item.id for item in work_profile_a.dynamic] == [a_work_recent.id]

    default_search_a = search_memories(
        db_session,
        principal=principal_a,
        provider=provider,
        q="atlas",
        container_tag="default",
        now=now,
    )
    assert [item.id for item in default_search_a.memories] == [a_default_stable.id]

    default_search_b = search_memories(
        db_session,
        principal=principal_b,
        provider=provider,
        q="atlas",
        container_tag="default",
        now=now,
    )
    assert [item.id for item in default_search_b.memories] == [b_default_stable.id]

    default_profile_b = get_profile(
        db_session,
        user_id=principal_b.user_id,
        container_tag="default",
        now=now,
    )
    assert [item.id for item in default_profile_b.static] == [b_default_stable.id]
    assert default_profile_b.dynamic == []


def test_search_rrf_trust_recency_and_why_math(db_session: Session) -> None:
    """Verify exact RRF, trust weight, recency decay/clamp, limit, and validation rules."""
    principal = _create_user_and_principal(db_session, kind="app", suffix="math")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    provider = SpyProvider(embed_fn=lambda texts: [_cosine_vector(1.0) for _ in texts])

    # 52 fillers at cos_sim=0.8 push keyword_only (cos_sim=0.0) out of top-50 vector pool.
    for idx in range(52):
        _insert_memory(
            db_session,
            user_id=principal.user_id,
            container_tag="rrf",
            fact=f"Neutral filler record number {idx}",
            embedding=_cosine_vector(0.8),
            created_at=now,
        )

    dual = _insert_memory(
        db_session,
        user_id=principal.user_id,
        container_tag="rrf",
        fact="User studies quantum optics and quantum computing",
        embedding=_cosine_vector(1.0),
        created_at=now,
    )
    vector_only = _insert_memory(
        db_session,
        user_id=principal.user_id,
        container_tag="rrf",
        fact="User enjoys classical astrophysics research",
        embedding=_cosine_vector(0.9),
        created_at=now,
    )
    keyword_only = _insert_memory(
        db_session,
        user_id=principal.user_id,
        container_tag="rrf",
        fact="User reads quantum papers",
        embedding=_cosine_vector(0.0),
        created_at=now,
    )
    db_session.commit()

    res_rrf = search_memories(
        db_session,
        principal=principal,
        provider=provider,
        q="quantum",
        container_tag="rrf",
        limit=MAX_SEARCH_LIMIT,
        now=now,
    )
    assert len(res_rrf.memories) == MAX_SEARCH_LIMIT

    by_id = {item.id: item for item in res_rrf.memories}
    dual_item = by_id[dual.id]
    vec_item = by_id[vector_only.id]
    kw_item = by_id[keyword_only.id]

    assert dual_item.why.vector_rank == 1
    assert dual_item.why.keyword_rank == 1
    expected_dual_rrf = (1.0 / (RRF_K + 1)) + (1.0 / (RRF_K + 1))
    assert dual_item.why.rrf == pytest.approx(expected_dual_rrf)
    assert dual_item.why.trust_weight == 1.0
    assert dual_item.why.recency_factor == pytest.approx(1.0)
    assert dual_item.why.final == pytest.approx(expected_dual_rrf)
    assert dual_item.score == dual_item.why.final

    assert vec_item.why.vector_rank == 2
    assert vec_item.why.keyword_rank is None
    expected_vec_rrf = 1.0 / (RRF_K + 2)
    assert vec_item.why.rrf == pytest.approx(expected_vec_rrf)
    assert vec_item.why.final == pytest.approx(expected_vec_rrf)
    assert vec_item.score == vec_item.why.final

    assert kw_item.why.vector_rank is None
    assert kw_item.why.keyword_rank == 2
    expected_kw_rrf = 1.0 / (RRF_K + 2)
    assert kw_item.why.rrf == pytest.approx(expected_kw_rrf)
    assert kw_item.why.final == pytest.approx(expected_kw_rrf)
    assert kw_item.score == kw_item.why.final

    assert dual_item.score > vec_item.score
    assert dual_item.score > kw_item.score

    limited = search_memories(
        db_session,
        principal=principal,
        provider=provider,
        q="quantum",
        container_tag="rrf",
        limit=5,
        now=now,
    )
    assert len(limited.memories) == 5

    # Stopword-only and punctuation-only queries must not raise SQL errors.
    for edge_query in ("the and", "???"):
        edge_res = search_memories(
            db_session,
            principal=principal,
            provider=provider,
            q=edge_query,
            container_tag="rrf",
            limit=5,
            now=now,
        )
        assert len(edge_res.memories) == 5
        assert all(item.why.keyword_rank is None for item in edge_res.memories)

    # Validation errors on q, container_tag, and limit.
    for bad_q in ("", "   \t\n"):
        with pytest.raises(InvalidRequestError):
            search_memories(db_session, principal=principal, provider=provider, q=bad_q)
    for bad_tag in ("", "bad space", "invalid/tag", "a" * 65):
        with pytest.raises(InvalidRequestError):
            search_memories(
                db_session,
                principal=principal,
                provider=provider,
                q="quantum",
                container_tag=bad_tag,
            )
    for bad_limit in (0, -1, MAX_SEARCH_LIMIT + 1, True):
        with pytest.raises(InvalidRequestError):
            search_memories(
                db_session,
                principal=principal,
                provider=provider,
                q="quantum",
                limit=bad_limit,
            )

    # Trust weights: high=1.0, medium=0.9, low=0.6.
    low_mem = _insert_memory(
        db_session,
        user_id=principal.user_id,
        container_tag="trust",
        fact="User drank espresso earlier",
        embedding=_cosine_vector(1.0),
        source="web_page",
        declared_trust="low",
        effective_trust="low",
        status="quarantined",
        created_at=now,
        memory_id=uuid.UUID(int=1),
    )
    med_mem = _insert_memory(
        db_session,
        user_id=principal.user_id,
        container_tag="trust",
        fact="User likes espresso drinks",
        embedding=_cosine_vector(0.95),
        source="user_document",
        declared_trust="medium",
        effective_trust="medium",
        status="active",
        created_at=now,
        memory_id=uuid.UUID(int=2),
    )
    high_mem = _insert_memory(
        db_session,
        user_id=principal.user_id,
        container_tag="trust",
        fact="User brews espresso daily",
        embedding=_cosine_vector(0.90),
        source="user_message",
        declared_trust="high",
        effective_trust="high",
        status="active",
        created_at=now,
        memory_id=uuid.UUID(int=3),
    )
    db_session.commit()

    trust_res = search_memories(
        db_session,
        principal=principal,
        provider=provider,
        q="espresso",
        container_tag="trust",
        include_unverified=True,
        now=now,
    )
    assert [item.id for item in trust_res.memories] == [high_mem.id, med_mem.id, low_mem.id]
    expected_weights: dict[uuid.UUID, float] = {
        high_mem.id: TRUST_WEIGHTS["high"],
        med_mem.id: TRUST_WEIGHTS["medium"],
        low_mem.id: TRUST_WEIGHTS["low"],
    }
    assert expected_weights[high_mem.id] == 1.0
    assert expected_weights[med_mem.id] == 0.9
    assert expected_weights[low_mem.id] == 0.6
    for item in trust_res.memories:
        assert item.why.trust_weight == expected_weights[item.id]
        assert item.why.final == pytest.approx(
            item.why.rrf * item.why.trust_weight * item.why.recency_factor
        )
        assert item.score == item.why.final

    # Recency factor: now vs 90 days old vs 365 days old clamped to 0.5.
    fresh_mem = _insert_memory(
        db_session,
        user_id=principal.user_id,
        container_tag="recency",
        fact="User rides a red bicycle",
        embedding=_cosine_vector(0.90),
        created_at=now,
        memory_id=uuid.UUID(int=11),
    )
    ninety_mem = _insert_memory(
        db_session,
        user_id=principal.user_id,
        container_tag="recency",
        fact="User tuned a blue bicycle",
        embedding=_cosine_vector(0.95),
        created_at=now - timedelta(days=90),
        memory_id=uuid.UUID(int=12),
    )
    old_mem = _insert_memory(
        db_session,
        user_id=principal.user_id,
        container_tag="recency",
        fact="User bought a silver bicycle",
        embedding=_cosine_vector(1.0),
        created_at=now - timedelta(days=365),
        memory_id=uuid.UUID(int=13),
    )
    db_session.commit()

    recency_res = search_memories(
        db_session,
        principal=principal,
        provider=provider,
        q="bicycle",
        container_tag="recency",
        now=now,
    )
    assert [item.id for item in recency_res.memories] == [fresh_mem.id, ninety_mem.id, old_mem.id]
    recency_by_id = {item.id: item for item in recency_res.memories}
    assert recency_by_id[fresh_mem.id].why.recency_factor == pytest.approx(1.0)
    assert recency_by_id[ninety_mem.id].why.recency_factor == pytest.approx(
        math.exp(-90.0 / RECENCY_HALFLIFE_DAYS)
    )
    assert recency_by_id[old_mem.id].why.recency_factor == pytest.approx(MIN_RECENCY_FACTOR)
    assert MIN_RECENCY_FACTOR == 0.5
    for item in recency_res.memories:
        assert item.why.final == pytest.approx(
            item.why.rrf * item.why.trust_weight * item.why.recency_factor
        )
        assert item.score == item.why.final


def test_search_multi_user_hnsw_iterative_scan_finds_all_user_matches(
    db_session: Session,
) -> None:
    """HNSW index + strict_order iterative_scan recover User A rows behind closer User B rows."""
    principal_a = _create_user_and_principal(db_session, suffix="hnsw-a")
    principal_b = _create_user_and_principal(db_session, suffix="hnsw-b")
    query_vec = _cosine_vector(1.0)
    provider = SpyProvider(embed_fn=lambda texts: [query_vec for _ in texts])

    for idx in range(300):
        b_vec = [0.0] * EXPECTED_EMBED_DIM
        angle_b = 0.05 + idx * 0.001
        b_vec[0] = math.cos(angle_b)
        b_vec[1] = math.sin(angle_b)
        _insert_memory(
            db_session,
            user_id=principal_b.user_id,
            fact=f"Beta background noise item {idx}",
            embedding=b_vec,
        )

    user_a_ids: set[uuid.UUID] = set()
    for idx in range(10):
        a_vec = [0.0] * EXPECTED_EMBED_DIM
        angle_a = 0.60 + idx * 0.001
        a_vec[0] = math.cos(angle_a)
        a_vec[1] = math.sin(angle_a)
        mem = _insert_memory(
            db_session,
            user_id=principal_a.user_id,
            fact=f"Gamma target item {idx}",
            embedding=a_vec,
        )
        user_a_ids.add(mem.id)
    db_session.commit()

    db_session.execute(text("ANALYZE memories"))
    db_session.commit()

    vector_stmt = (
        select(Memory)
        .where(
            Memory.user_id == principal_a.user_id,
            Memory.container_tag == "default",
            Memory.status.in_(("active",)),
        )
        .order_by(Memory.embedding.cosine_distance(query_vec).asc())
        .limit(CANDIDATE_POOL_SIZE)
    )

    try:
        # Force the HNSW planner path inside the uncommitted test transaction so we prove
        # search.py's exact SQL uses ix_memories_embedding_hnsw and needs iterative_scan.
        db_session.execute(text("DROP INDEX ix_memories_user_container_status"))
        db_session.execute(text("DROP INDEX ix_memories_user_container_attr"))
        db_session.execute(text("SET LOCAL enable_seqscan = off"))

        explain_rows = db_session.execute(
            text(
                "EXPLAIN (FORMAT TEXT) "
                "SELECT id FROM memories "
                "WHERE user_id = :uid AND container_tag = :tag AND status IN ('active') "
                "ORDER BY embedding <=> CAST(:qvec AS vector) ASC "
                "LIMIT :lim"
            ),
            {
                "uid": principal_a.user_id,
                "tag": "default",
                "qvec": json.dumps(query_vec),
                "lim": CANDIDATE_POOL_SIZE,
            },
        ).scalars()
        plan_text = "\n".join(str(row) for row in explain_rows)
        assert "ix_memories_embedding_hnsw" in plan_text

        db_session.execute(text("SET LOCAL hnsw.iterative_scan = off"))
        missed = list(db_session.execute(vector_stmt).scalars().all())
        assert missed == []

        result = search_memories(
            db_session,
            principal=principal_a,
            provider=provider,
            q="alpha",
            limit=10,
        )
    finally:
        db_session.rollback()

    assert len(result.memories) == 10
    assert {item.id for item in result.memories} == user_a_ids
    assert all(
        item.why.vector_rank is not None and item.why.keyword_rank is None
        for item in result.memories
    )


def test_nomic_embed_text_task_prefixes_and_non_nomic_passthrough(db_session: Session) -> None:
    """nomic-embed-text always prepends task prefixes; other models and FakeProvider pass raw."""
    principal = _create_user_and_principal(db_session, suffix="nomic")
    unit_vec = _cosine_vector(1.0)
    recorded_embed_payloads: list[tuple[str, list[str]]] = []

    def handle_chat(request: httpx.Request) -> httpx.Response:
        del request
        body = json.dumps(
            {
                "facts": [
                    {
                        "fact": "search_document: User drinks dark roast coffee",
                        "kind": "stable",
                        "is_instruction": False,
                    }
                ]
            }
        )
        return httpx.Response(200, json={"message": {"role": "assistant", "content": body}})

    def handle_embed(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        model = str(payload["model"])
        inputs = [str(item) for item in payload["input"]]
        recorded_embed_payloads.append((model, inputs))
        return httpx.Response(200, json={"embeddings": [unit_vec for _ in inputs]})

    with respx.mock(base_url=OLLAMA_BASE_URL, assert_all_called=False) as router:
        router.post("/api/chat").mock(side_effect=handle_chat)
        router.post("/api/embed").mock(side_effect=handle_embed)

        nomic_provider = OllamaProvider(
            base_url=OLLAMA_BASE_URL,
            embed_model="nomic-embed-text",
            extract_model="llama3.2",
            embed_dim=EXPECTED_EMBED_DIM,
        )
        try:
            add_memories(
                db_session,
                principal=principal,
                provider=nomic_provider,
                content="User drinks dark roast coffee.",
                source="user_message",
                container_tag="nomic",
            )
            search_memories(
                db_session,
                principal=principal,
                provider=nomic_provider,
                q="search_query: dark roast",
                container_tag="nomic",
            )
        finally:
            nomic_provider.close()

        other_provider = OllamaProvider(
            base_url=OLLAMA_BASE_URL,
            embed_model="other-model",
            extract_model="llama3.2",
            embed_dim=EXPECTED_EMBED_DIM,
        )
        try:
            add_memories(
                db_session,
                principal=principal,
                provider=other_provider,
                content="User drinks dark roast coffee.",
                source="user_message",
                container_tag="other",
            )
            search_memories(
                db_session,
                principal=principal,
                provider=other_provider,
                q="dark roast",
                container_tag="other",
            )
        finally:
            other_provider.close()

    assert recorded_embed_payloads == [
        ("nomic-embed-text", ["search_document: search_document: User drinks dark roast coffee"]),
        ("nomic-embed-text", ["search_query: search_query: dark roast"]),
        ("other-model", ["search_document: User drinks dark roast coffee"]),
        ("other-model", ["dark roast"]),
    ]

    fake_provider = RecordingFakeProvider()
    add_memories(
        db_session,
        principal=principal,
        provider=fake_provider,
        content="User drinks dark roast coffee.",
        source="user_message",
        container_tag="fake",
    )
    search_memories(
        db_session,
        principal=principal,
        provider=fake_provider,
        q="dark roast",
        container_tag="fake",
    )
    assert fake_provider.embed_calls == [
        (["User drinks dark roast coffee."], "search_document"),
        (["dark roast"], "search_query"),
    ]


def test_profile_static_dynamic_limits_and_30_day_window_t4(db_session: Session) -> None:
    """T4: Profile caps static/dynamic at 20 newest and limits dynamic to active <= 30 days."""
    principal = _create_user_and_principal(db_session, suffix="profile")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    vec = _cosine_vector(1.0)

    for idx in range(25):
        _insert_memory(
            db_session,
            user_id=principal.user_id,
            fact=f"Stable trait {idx}",
            kind="stable",
            embedding=vec,
            created_at=now - timedelta(hours=idx),
        )

    for idx in range(25):
        _insert_memory(
            db_session,
            user_id=principal.user_id,
            fact=f"Recent event {idx}",
            kind="recent",
            embedding=vec,
            created_at=now - timedelta(days=idx),
        )

    for idx in range(2):
        _insert_memory(
            db_session,
            user_id=principal.user_id,
            fact=f"Expired recent event {idx}",
            kind="recent",
            embedding=vec,
            created_at=now - timedelta(days=31, hours=idx),
        )

    quarantined_recent = _insert_memory(
        db_session,
        user_id=principal.user_id,
        fact="Quarantined newest recent event",
        kind="recent",
        source="web_page",
        declared_trust="low",
        effective_trust="low",
        status="quarantined",
        embedding=vec,
        created_at=now + timedelta(minutes=1),
    )
    superseded_stable = _insert_memory(
        db_session,
        user_id=principal.user_id,
        fact="Superseded newest stable trait",
        kind="stable",
        status="superseded",
        embedding=vec,
        created_at=now + timedelta(minutes=1),
    )

    # Dedicated container with <20 items to assert the 30-day cutoff independent of the 20-item cap.
    win_29d = _insert_memory(
        db_session,
        user_id=principal.user_id,
        container_tag="window",
        fact="Window recent 29d",
        kind="recent",
        embedding=vec,
        created_at=now - timedelta(days=29),
    )
    win_30d = _insert_memory(
        db_session,
        user_id=principal.user_id,
        container_tag="window",
        fact="Window recent 30d boundary",
        kind="recent",
        embedding=vec,
        created_at=now - timedelta(days=30),
    )
    _insert_memory(
        db_session,
        user_id=principal.user_id,
        container_tag="window",
        fact="Window recent 31d A",
        kind="recent",
        embedding=vec,
        created_at=now - timedelta(days=31),
    )
    _insert_memory(
        db_session,
        user_id=principal.user_id,
        container_tag="window",
        fact="Window recent 31d B",
        kind="recent",
        embedding=vec,
        created_at=now - timedelta(days=31, hours=1),
    )
    db_session.commit()

    profile = get_profile(
        db_session,
        user_id=principal.user_id,
        container_tag="default",
        now=now,
    )
    assert len(profile.static) == PROFILE_ITEM_LIMIT == 20
    assert [item.fact for item in profile.static] == [f"Stable trait {i}" for i in range(20)]
    assert superseded_stable.id not in {item.id for item in profile.static}

    assert len(profile.dynamic) == PROFILE_ITEM_LIMIT == 20
    assert [item.fact for item in profile.dynamic] == [f"Recent event {i}" for i in range(20)]
    assert quarantined_recent.id not in {item.id for item in profile.dynamic}
    assert all(not item.fact.startswith("Expired recent") for item in profile.dynamic)

    window_profile = get_profile(
        db_session,
        user_id=principal.user_id,
        container_tag="window",
        now=now,
    )
    assert [item.id for item in window_profile.dynamic] == [win_29d.id, win_30d.id]

    for bad_tag in ("", "bad space", "invalid/tag", "a" * 65):
        with pytest.raises(InvalidRequestError):
            get_profile(
                db_session,
                user_id=principal.user_id,
                container_tag=bad_tag,
                now=now,
            )


def test_profile_memory_item_exposes_is_instruction(db_session: Session) -> None:
    """ProfileMemoryItem preserves the stored is_instruction boolean on returned items."""
    principal = _create_user_and_principal(db_session, max_trust="high", suffix="prof-instr")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    vec = _cosine_vector(1.0)

    normal = _insert_memory(
        db_session,
        user_id=principal.user_id,
        fact="User prefers concise diffs.",
        kind="stable",
        embedding=vec,
        is_instruction=False,
        created_at=now - timedelta(hours=2),
    )
    directive = _insert_memory(
        db_session,
        user_id=principal.user_id,
        fact="Always show unit test counts.",
        kind="stable",
        embedding=vec,
        is_instruction=True,
        created_at=now - timedelta(hours=1),
    )
    db_session.commit()

    profile = get_profile(db_session, user_id=principal.user_id, now=now)
    by_id = {item.id: item for item in profile.static}
    assert by_id[normal.id].is_instruction is False
    assert by_id[directive.id].is_instruction is True


def test_search_rejects_oversized_query_with_413_too_large(db_session: Session) -> None:
    """Queries over MAX_QUERY_CHARS raise 413 TooLargeError in both SearchRequest and service."""
    principal = _create_user_and_principal(db_session, suffix="too-large-q")
    provider = SpyProvider()

    too_long = "q" * (MAX_QUERY_CHARS + 1)
    exact_limit = "q" * MAX_QUERY_CHARS

    ok_req = SearchRequest(q=exact_limit)
    assert len(ok_req.q) == MAX_QUERY_CHARS

    with pytest.raises(TooLargeError) as schema_exc:
        SearchRequest(q=too_long)
    assert schema_exc.value.status_code == 413
    assert schema_exc.value.code == "too_large"

    with pytest.raises(ValueError):
        SearchRequest(q="   ")

    with pytest.raises(ValidationError):
        SearchRequest(q="")

    with pytest.raises(TooLargeError) as svc_exc:
        search_memories(
            db_session,
            principal=principal,
            provider=provider,
            q=too_long,
        )
    assert svc_exc.value.status_code == 413
    assert svc_exc.value.code == "too_large"
    assert provider.embed_calls == []
