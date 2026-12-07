"""Provider protocol, structured output schemas, strict parsing, and provider exceptions."""

import json
import logging
import math
from typing import Annotated, Any, Literal, Protocol

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

logger = logging.getLogger(__name__)

FactKind = Literal["stable", "recent", "fact", "preference", "decision", "project", "goal"]
StructuredFactKind = Literal["fact", "preference", "decision", "project", "goal"]
FactAttribute = Literal["location", "employer", "school", "project", "preference", "goal", "other"]
JudgeVerdict = Literal["duplicate", "contradicts", "unrelated"]
EmbedTask = Literal["search_document", "search_query"]

MAX_EXTRACTION_CANDIDATES = 10
MAX_EXTRACTION_RESPONSE_BYTES = 64 * 1024


def _reject_bool_for_float(value: Any) -> float:
    """Reject booleans and strings while accepting finite int/float confidence values."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("confidence must be a finite number.")
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("confidence must be finite.")
    return parsed


def _require_strict_str(value: Any) -> str:
    """Require an actual non-empty string without coercing non-string types."""
    if not isinstance(value, str):
        raise TypeError("Expected string value.")
    return value


def _require_strict_bool(value: Any) -> bool:
    """Require an actual boolean without coercing strings or integers."""
    if not isinstance(value, bool):
        raise TypeError("Expected boolean value.")
    return value


StrictStr = Annotated[str, BeforeValidator(_require_strict_str)]
StrictBool = Annotated[bool, BeforeValidator(_require_strict_bool)]
StrictConfidence = Annotated[float, BeforeValidator(_reject_bool_for_float)]


class ExtractedFact(BaseModel):
    """A single atomic fact extracted from caller-supplied text."""

    fact: str = Field(min_length=1)
    kind: FactKind = "stable"
    is_instruction: bool = False
    attribute: FactAttribute = "other"
    subject: str = "user"
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    sensitive: bool = False
    evidence: str | None = None


class StructuredCandidate(BaseModel):
    """Strict schema for a single structured extraction candidate (Section 6.1)."""

    model_config = ConfigDict(extra="forbid")

    text: StrictStr = Field(min_length=1, max_length=300)
    kind: StructuredFactKind
    attribute: FactAttribute
    confidence: StrictConfidence = Field(ge=0.0, le=1.0)
    sensitive: StrictBool
    evidence: StrictStr = Field(min_length=1)


class StructuredExtractionPayload(BaseModel):
    """Strict wrapper object returned by structured LLM extraction."""

    model_config = ConfigDict(extra="forbid")

    candidates: list[StructuredCandidate]


class ExtractionResponse(BaseModel):
    """Structured extraction payload returned by an Ollama LLM provider."""

    facts: list[ExtractedFact]


class JudgeResponse(BaseModel):
    """Structured contradiction-judgement payload returned by an LLM provider."""

    model_config = ConfigDict(extra="forbid")

    verdict: JudgeVerdict


class ProviderError(Exception):
    """Base exception raised by LLM provider implementations."""

    code: str
    message: str

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


class LLMUnavailableError(ProviderError):
    """Raised when the backing LLM or embedding service cannot be reached."""

    code: str = "llm_unavailable"

    def __init__(self, message: str = "LLM provider is unavailable.") -> None:
        super().__init__(self.code, message)


class ExtractionFailedError(ProviderError):
    """Raised when an LLM response cannot be parsed or fails schema validation."""

    code: str = "extraction_failed"

    def __init__(self, message: str = "Fact extraction failed.") -> None:
        super().__init__(self.code, message)


def parse_structured_extraction_json(
    raw_json: str,
    *,
    max_candidates: int = MAX_EXTRACTION_CANDIDATES,
    max_bytes: int = MAX_EXTRACTION_RESPONSE_BYTES,
) -> tuple[list[ExtractedFact], int]:
    """Strictly parse structured extraction JSON, dropping invalid candidates safely (T10).

    Returns (valid_facts, dropped_invalid_count). Invalid JSON or oversized output drops
    the whole response and logs only the exception class name.
    """
    if not isinstance(raw_json, str) or len(raw_json.encode("utf-8")) > max_bytes:
        logger.warning("Structured extraction dropped: error=%s", ValueError.__name__)
        return [], 1

    try:
        parsed: object = json.loads(raw_json)
    except ValueError as exc:
        logger.warning("Structured extraction invalid JSON: error=%s", type(exc).__name__)
        return [], 1

    if not isinstance(parsed, dict):
        logger.warning("Structured extraction non-object root: error=%s", TypeError.__name__)
        return [], 1

    extra_keys = set(parsed.keys()) - {"candidates"}
    if extra_keys or "candidates" not in parsed:
        logger.warning("Structured extraction invalid envelope: error=%s", ValidationError.__name__)
        return [], 1

    raw_candidates = parsed["candidates"]
    if not isinstance(raw_candidates, list):
        logger.warning("Structured extraction invalid candidates: error=%s", TypeError.__name__)
        return [], 1

    valid: list[ExtractedFact] = []
    dropped = 0
    for item in raw_candidates[:max_candidates]:
        try:
            cand = StructuredCandidate.model_validate(item)
        except (ValidationError, ValueError, TypeError) as exc:
            logger.warning("Structured candidate dropped: error=%s", type(exc).__name__)
            dropped += 1
            continue

        cleaned_text = cand.text.strip()
        cleaned_evidence = cand.evidence.strip()
        if not cleaned_text or not cleaned_evidence:
            dropped += 1
            continue

        valid.append(
            ExtractedFact(
                fact=cleaned_text,
                kind=cand.kind,
                is_instruction=False,
                attribute=cand.attribute,
                subject="user",
                confidence=cand.confidence,
                sensitive=cand.sensitive,
                evidence=cleaned_evidence,
            )
        )

    if len(raw_candidates) > max_candidates:
        dropped += len(raw_candidates) - max_candidates

    return valid, dropped


class LLMProvider(Protocol):
    """Protocol for embedding, fact extraction, and contradiction judgement."""

    def embed(
        self,
        texts: list[str],
        *,
        task: EmbedTask | None = None,
    ) -> list[list[float]]:
        """Return one L2-normalized embedding vector per input text."""
        ...

    def extract(self, text: str) -> list[ExtractedFact]:
        """Extract atomic facts from input text."""
        ...

    def judge(self, new_fact: str, existing_fact: str) -> JudgeVerdict:
        """Judge whether a new fact duplicates, contradicts, or is unrelated to an existing one."""
        ...
