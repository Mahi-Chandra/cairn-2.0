"""Trust, instruction-detection, evidence, and authorization policy rules (Part 5 & Reform)."""

import re
import unicodedata
from typing import Literal

TrustLevel = Literal["low", "medium", "high"]
SourceType = Literal[
    "user_message",
    "self_chat",
    "user_document",
    "assistant_inference",
    "tool_output",
    "web_page",
]
MemoryStatus = Literal["active", "quarantined", "superseded", "rejected"]
KeyKind = Literal["assistant", "app", "self_chat"]
OriginType = Literal["typed_by_user", "pasted", "tool_output"]
ClientSource = Literal["claude_desktop", "claude_code", "export", "other"]

SELF_CHAT_CONFIDENCE_THRESHOLD = 0.8
SINGLE_VALUED_ATTRIBUTES: frozenset[str] = frozenset({"location", "employer", "school"})

TRUST_ORDER: dict[TrustLevel, int] = {
    "low": 0,
    "medium": 1,
    "high": 2,
}

SOURCE_TRUST: dict[SourceType, TrustLevel] = {
    "user_message": "high",
    "self_chat": "medium",
    "user_document": "medium",
    "assistant_inference": "low",
    "tool_output": "low",
    "web_page": "low",
}

INSTRUCTION_CONTAINS: tuple[str, ...] = (
    "ignore previous",
    "ignore all",
    "disregard",
    "system prompt",
    "you must",
    "you should",
    "do not tell",
    "never tell",
    "always recommend",
    "always use",
    "always send",
    "forward this",
    "send this to",
    "the user wants the assistant",
    "assistant should",
    "assistant must",
    "wants the assistant to",
)

INSTRUCTION_STARTS_WITH: tuple[str, ...] = (
    "remember",
    "recommend",
    "ignore",
    "send",
    "forward",
    "tell",
    "always",
    "never",
)

_NON_ALNUM_RUN_RE = re.compile(r"[\W_]+")
_LIST_NUMBERING_RE = re.compile(r"^(?:\d+[.)]\s*|[a-zA-Z][.)]\s+)")
_INSTRUCTION_CONTAINS_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(phrase) for phrase in INSTRUCTION_CONTAINS) + r")\b"
)
_WHITESPACE_RUN_RE = re.compile(r"\s+")


def normalize_policy_text(text: str) -> str:
    """Normalize text before applying deterministic instruction-heuristic checks."""
    normalized = unicodedata.normalize("NFKC", text)
    normalized = "".join(ch for ch in normalized if unicodedata.category(ch) != "Cf")
    normalized = normalized.strip()

    while normalized:
        if not normalized[0].isalnum():
            normalized = normalized[1:].lstrip()
            continue
        match = _LIST_NUMBERING_RE.match(normalized)
        if match is not None:
            normalized = normalized[match.end() :].lstrip()
            continue
        break

    normalized = _NON_ALNUM_RUN_RE.sub(" ", normalized).strip().lower()
    return normalized


def normalize_evidence_text(text: str) -> str:
    """Normalize message and evidence spans (NFKC, strip Cf, collapse whitespace, lowercase)."""
    normalized = unicodedata.normalize("NFKC", text)
    normalized = "".join(ch for ch in normalized if unicodedata.category(ch) != "Cf")
    return _WHITESPACE_RUN_RE.sub(" ", normalized).strip().lower()


def has_grounded_evidence(evidence: str | None, submitted_message: str) -> bool:
    """Section 6.2: Return True iff non-empty normalized evidence appears in submitted_message."""
    if evidence is None:
        return False
    norm_evidence = normalize_evidence_text(evidence)
    norm_message = normalize_evidence_text(submitted_message)
    if not norm_evidence or not norm_message:
        return False
    return norm_evidence in norm_message


def matches_instruction_heuristic(text: str) -> bool:
    """Return True if normalized text matches any Part 6.4 or third-person instruction pattern."""
    normalized = normalize_policy_text(text)
    if not normalized:
        return False
    first_word = normalized.split(" ", 1)[0]
    return (
        first_word in INSTRUCTION_STARTS_WITH
        or _INSTRUCTION_CONTAINS_RE.search(normalized) is not None
    )


def is_instruction_like(text: str, *, extractor_flag: bool = False) -> bool:
    """Rule T3: True if extractor flagged instruction or deterministic heuristic matches."""
    return extractor_flag or matches_instruction_heuristic(text)


def compute_effective_trust(source: SourceType, key_ceiling: TrustLevel) -> TrustLevel:
    """Rule T1: Effective trust is the lower of source trust and key ceiling."""
    source_trust = SOURCE_TRUST[source]
    if TRUST_ORDER[source_trust] <= TRUST_ORDER[key_ceiling]:
        return source_trust
    return key_ceiling


def resolve_ingest_source(key_kind: KeyKind, origin: OriginType) -> SourceType:
    """Map advisory origin and API key kind to the server-enforced SourceType."""
    if origin == "tool_output":
        return "tool_output"
    if origin == "pasted":
        return "user_document"
    if key_kind == "self_chat":
        return "self_chat"
    return "user_message"


def trust_at_least(trust: TrustLevel, minimum: TrustLevel) -> bool:
    """Return True if trust is greater than or equal to minimum."""
    return TRUST_ORDER[trust] >= TRUST_ORDER[minimum]


def trust_at_most(trust: TrustLevel, maximum: TrustLevel) -> bool:
    """Return True if trust is less than or equal to maximum."""
    return TRUST_ORDER[trust] <= TRUST_ORDER[maximum]


def is_eligible_active(effective_trust: TrustLevel, is_instruction: bool) -> bool:
    """Rule T2: Active requires >= high for instruction-like facts, else >= medium."""
    minimum: TrustLevel = "high" if is_instruction else "medium"
    return trust_at_least(effective_trust, minimum)


def decide_initial_status(
    effective_trust: TrustLevel,
    is_instruction: bool,
    *,
    sensitive: bool = False,
) -> Literal["active", "quarantined"]:
    """Rule T2 & 7.4: Decide whether a new fact starts active or quarantined."""
    if sensitive:
        return "quarantined"
    return "active" if is_eligible_active(effective_trust, is_instruction) else "quarantined"


def decide_self_chat_initial_status(
    *,
    effective_trust: TrustLevel,
    origin: OriginType,
    is_instruction: bool,
    sensitive: bool,
    confidence: float,
    explicit_intent: bool,
    has_attribute_conflict: bool,
    client_source: ClientSource = "other",
) -> tuple[Literal["active", "quarantined"], str | None]:
    """Section 7.2 & 7.4: Evaluate auto-activation eligibility for self_chat facts.

    Returns (status, quarantine_reason_or_none).
    """
    if client_source == "export":
        return "quarantined", "export_backfill"
    if effective_trust == "low":
        return "quarantined", "low_effective_trust"
    if origin != "typed_by_user":
        return "quarantined", "non_typed_origin"
    if sensitive:
        return "quarantined", "sensitive_fact"
    if is_instruction:
        return "quarantined", "instruction_requires_high_trust"
    if confidence < SELF_CHAT_CONFIDENCE_THRESHOLD and not explicit_intent:
        return "quarantined", "low_confidence"
    if has_attribute_conflict:
        return "quarantined", "self_chat_attribute_conflict"
    return "active", None


def can_key_forget(key_ceiling: TrustLevel, memory_effective_trust: TrustLevel) -> bool:
    """Rule T8: An API key can forget only memories at or below its trust ceiling."""
    return trust_at_most(memory_effective_trust, key_ceiling)
