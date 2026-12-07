"""Unit tests for Section 6.3 attribute-based supersession regardless of cosine similarity."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.keys import Principal, create_api_key
from app.config import EXPECTED_EMBED_DIM
from app.memory.service import add_memories, approve_memory
from app.models import Memory, User
from app.providers.base import EmbedTask, ExtractedFact, JudgeVerdict


class _OrthogonalLocationProvider:
    """Emit orthogonal vectors (0.0 cosine similarity) for Bhopal vs Pune."""

    def __init__(self, fact: str, evidence: str) -> None:
        self._fact = fact
        self._evidence = evidence

    def embed(self, texts: list[str], *, task: EmbedTask | None = None) -> list[list[float]]:
        del task
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.0] * EXPECTED_EMBED_DIM
            if "bhopal" in text.lower():
                vec[0] = 1.0
            elif "pune" in text.lower():
                vec[1] = 1.0
            else:
                vec[2] = 1.0
            vectors.append(vec)
        return vectors

    def extract(self, text: str) -> list[ExtractedFact]:
        del text
        return [
            ExtractedFact(
                fact=self._fact,
                kind="fact",
                attribute="location",
                subject="user",
                confidence=0.95,
                sensitive=False,
                evidence=self._evidence,
            )
        ]

    def judge(self, new_fact: str, existing_fact: str) -> JudgeVerdict:
        del new_fact, existing_fact
        return "unrelated"


def test_attribute_supersession_lives_in_bhopal_then_moved_to_pune(db_session: Session) -> None:
    """Bhopal -> Pune supersedes Bhopal via attribute=location even at 0.0 cosine similarity."""
    user = User(
        google_sub=f"sub-{uuid.uuid4().hex}",
        email="attr-sup@example.com",
        name="Attr Sup",
    )
    db_session.add(user)
    db_session.flush()
    key_row, _ = create_api_key(
        db_session,
        user_id=user.id,
        name="high-key",
        kind="app",
        max_trust="high",
    )
    db_session.commit()
    principal = Principal(
        user_id=user.id,
        key_id=key_row.id,
        key_kind="app",
        max_trust="high",
    )

    first = add_memories(
        db_session,
        principal=principal,
        provider=_OrthogonalLocationProvider("User lives in Bhopal.", "live in Bhopal"),
        content="I live in Bhopal.",
        source="user_message",
    )
    assert first.counts.active == 1
    bhopal_id = first.memories[0].id

    second = add_memories(
        db_session,
        principal=principal,
        provider=_OrthogonalLocationProvider("User moved to Pune.", "moved to Pune"),
        content="I moved to Pune.",
        source="user_message",
    )
    assert second.counts.active == 1
    pune_id = second.memories[0].id

    active_rows = list(
        db_session.execute(
            select(Memory).where(Memory.user_id == user.id, Memory.status == "active")
        )
        .scalars()
        .all()
    )
    assert len(active_rows) == 1
    assert active_rows[0].id == pune_id
    assert active_rows[0].fact == "User moved to Pune."

    old_row = db_session.get(Memory, bhopal_id)
    assert old_row is not None
    assert old_row.status == "superseded"
    assert old_row.superseded_by == pune_id

    # Approving a quarantined Jaipur location fact via S4 supersedes Pune too.
    q_mem = Memory(
        user_id=user.id,
        container_tag="default",
        fact="User moved to Jaipur.",
        kind="fact",
        attribute="location",
        subject="user",
        confidence=0.95,
        sensitive=False,
        embedding=_OrthogonalLocationProvider("", "").embed(["Jaipur"])[0],
        source="self_chat",
        client_source="claude_desktop",
        declared_trust="medium",
        effective_trust="medium",
        status="quarantined",
    )
    db_session.add(q_mem)
    db_session.commit()

    outcome = approve_memory(
        db_session,
        provider=_OrthogonalLocationProvider("", ""),
        user_id=user.id,
        memory_id=q_mem.id,
    )
    assert outcome == "active"

    pune_row = db_session.get(Memory, pune_id)
    assert pune_row is not None
    assert pune_row.status == "superseded"
    assert pune_row.superseded_by == q_mem.id
