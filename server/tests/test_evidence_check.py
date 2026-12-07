"""Unit tests for Section 6.2 server-side evidence grounding checks."""

import uuid

from sqlalchemy.orm import Session

from app.auth.keys import Principal, create_api_key
from app.config import EXPECTED_EMBED_DIM
from app.memory.policy import has_grounded_evidence
from app.memory.service import add_memories
from app.models import User
from app.providers.base import EmbedTask, ExtractedFact, JudgeVerdict


class _EvidenceStubProvider:
    def __init__(self, facts: list[ExtractedFact]) -> None:
        self._facts = facts

    def embed(self, texts: list[str], *, task: EmbedTask | None = None) -> list[list[float]]:
        del task
        vec = [0.0] * EXPECTED_EMBED_DIM
        vec[0] = 1.0
        return [vec for _ in texts]

    def extract(self, text: str) -> list[ExtractedFact]:
        del text
        return list(self._facts)

    def judge(self, new_fact: str, existing_fact: str) -> JudgeVerdict:
        del new_fact, existing_fact
        return "unrelated"


def _make_principal(db_session: Session) -> Principal:
    user = User(
        google_sub=f"sub-{uuid.uuid4().hex}",
        email=f"ev-{uuid.uuid4().hex[:8]}@example.com",
        name="Evidence User",
    )
    db_session.add(user)
    db_session.flush()
    key_row, _ = create_api_key(
        db_session,
        user_id=user.id,
        name="claude-desktop-self",
        kind="self_chat",
        max_trust="medium",
    )
    db_session.commit()
    return Principal(
        user_id=user.id,
        key_id=key_row.id,
        key_kind="self_chat",
        max_trust="medium",
    )


def test_evidence_normalization_passes_and_absent_or_other_message_drops(
    db_session: Session,
) -> None:
    """Grounded evidence passes after normalization; hallucinated or cross-message drops."""
    # Direct helper checks (NFKC, zero-width Cf, whitespace collapse, case folding)
    msg = "I moved to\u200b   Ｐｕｎｅ  last month."
    assert has_grounded_evidence("moved to pune", msg) is True
    assert has_grounded_evidence("moved to mumbai", msg) is False
    assert has_grounded_evidence("", msg) is False
    assert has_grounded_evidence(None, msg) is False

    principal = _make_principal(db_session)

    # First message mentions Pune; second message mentions only coffee.
    add_memories(
        db_session,
        principal=principal,
        provider=_EvidenceStubProvider(
            [
                ExtractedFact(
                    fact="User lives in Pune.",
                    kind="fact",
                    attribute="location",
                    confidence=0.95,
                    sensitive=False,
                    evidence="moved to Pune",
                )
            ]
        ),
        content="I moved to Pune last month.",
        source="self_chat",
    )

    # Second message tries to emit a hallucinated fact and a fact quoting message 1.
    res = add_memories(
        db_session,
        principal=principal,
        provider=_EvidenceStubProvider(
            [
                ExtractedFact(
                    fact="User drinks espresso daily.",
                    kind="preference",
                    attribute="preference",
                    confidence=0.95,
                    sensitive=False,
                    evidence="drinks espresso",
                ),
                ExtractedFact(
                    fact="User lives in Pune.",
                    kind="fact",
                    attribute="location",
                    confidence=0.95,
                    sensitive=False,
                    evidence="moved to Pune",
                ),
                ExtractedFact(
                    fact="User likes black coffee.",
                    kind="preference",
                    attribute="preference",
                    confidence=0.95,
                    sensitive=False,
                    evidence="  LIKE\u200b   black   coffee ",
                ),
            ]
        ),
        content="I like black coffee in the morning.",
        source="self_chat",
    )

    assert res.counts.ungrounded_dropped == 2
    assert res.counts.active == 1
    assert [m.fact for m in res.memories] == ["User likes black coffee."]
