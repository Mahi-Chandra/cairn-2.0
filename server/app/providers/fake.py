"""Deterministic offline fake LLM provider for tests and local development."""

import hashlib
import math
import re

from app.config import EXPECTED_EMBED_DIM
from app.memory.policy import matches_instruction_heuristic
from app.providers.base import EmbedTask, ExtractedFact, FactKind, JudgeVerdict

_WORD_RE = re.compile(r"[^\W_']+(?:'[^\W_']+)*")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_WHITESPACE_RE = re.compile(r"\s+")

_RECENT_MARKERS: tuple[str, ...] = (
    "today",
    "currently",
    "right now",
    "this week",
)


def _normalize_for_judge(text: str) -> str:
    """Normalize text for deterministic duplicate and contradiction comparison."""
    return _WHITESPACE_RE.sub(" ", text.strip().lower()).rstrip(".!?")


class FakeProvider:
    """Deterministic in-process implementation of LLMProvider without network calls."""

    def __init__(self, dim: int = EXPECTED_EMBED_DIM) -> None:
        if dim <= 0:
            raise ValueError("Embedding dimension must be positive.")
        self.dim = dim

    def embed(
        self,
        texts: list[str],
        *,
        task: EmbedTask | None = None,
    ) -> list[list[float]]:
        """Embed texts via deterministic MD5 word hashing and L2 normalization."""
        del task
        vectors: list[list[float]] = []
        for text in texts:
            words = _WORD_RE.findall(text.lower())
            if not words:
                vec = [0.0] * self.dim
                vec[0] = 1.0
                vectors.append(vec)
                continue

            vec = [0.0] * self.dim
            for word in words:
                digest = hashlib.md5(word.encode("utf-8")).digest()
                slot = int.from_bytes(digest[:4], "big") % self.dim
                vec[slot] += 1.0

            norm = math.sqrt(sum(value * value for value in vec))
            vectors.append([value / norm for value in vec])
        return vectors

    def extract(self, text: str) -> list[ExtractedFact]:
        """Split text into sentences and classify kind and instruction-likeness."""
        stripped = text.strip()
        if not stripped:
            return []

        facts: list[ExtractedFact] = []
        for raw_sentence in _SENTENCE_SPLIT_RE.split(stripped):
            sentence = raw_sentence.strip()
            if not sentence:
                continue
            lowered = sentence.lower()
            kind: FactKind = (
                "recent" if any(marker in lowered for marker in _RECENT_MARKERS) else "stable"
            )
            facts.append(
                ExtractedFact(
                    fact=sentence,
                    kind=kind,
                    is_instruction=matches_instruction_heuristic(sentence),
                )
            )
        return facts

    def judge(self, new_fact: str, existing_fact: str) -> JudgeVerdict:
        """Heuristically judge whether two facts are duplicate, contradicting, or unrelated."""
        new_norm = _normalize_for_judge(new_fact)
        existing_norm = _normalize_for_judge(existing_fact)
        if new_norm == existing_norm:
            return "duplicate"

        new_words = new_norm.split()
        existing_words = existing_norm.split()
        if len(new_words) >= 3 and len(existing_words) >= 3 and new_words[:3] == existing_words[:3]:
            return "contradicts"

        return "unrelated"
