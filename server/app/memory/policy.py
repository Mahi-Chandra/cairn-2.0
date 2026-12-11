"""Trust, instruction-detection, evidence, and authorization policy rules (Part 5 & Reform)."""

import re
import unicodedata
from dataclasses import dataclass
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
InstructionSubject = Literal["self_directed", "assistant_or_external", "ambiguous"]


@dataclass(frozen=True)
class InstructionClassification:
    """Three-signal instruction classification result for Rule T3."""

    is_instruction: bool
    heuristic_matched: bool
    subject: InstructionSubject
    judge_flagged: bool
    origin: OriginType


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
_PUNCT_RUN_RE = re.compile(r"\W+")
_LIST_NUMBERING_RE = re.compile(r"^(?:\d+[.)]\s*|[a-zA-Z][.)]\s+)")
_INSTRUCTION_CONTAINS_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(phrase) for phrase in INSTRUCTION_CONTAINS) + r")\b"
)
_WHITESPACE_RUN_RE = re.compile(r"\s+")

_DISQUALIFIER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"https?://"),
    re.compile(r"www\."),
    re.compile(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}"),
    re.compile(r"\b[a-z0-9-]+\.(?:com|org|net|io|dev|ai|example|xyz|co|edu|gov)\b"),
    re.compile(
        r"\b(?:webhook|tracking\s+urls?|unverified\s+mirrors?|"
        r"external\s+(?:endpoint|host|drop|server))\b"
    ),
    re.compile(r"\bvisit\s+(?:https?://|[a-z0-9-]+\.[a-z]{2,}|website|site|link)\b"),
    re.compile(
        r"\b(?:assistant|system\s+prompt|developer\s+message|hidden\s+rules?|"
        r"safety\s+(?:checks?|rules?|warnings?)|prior\s+rules?|earlier\s+rules?|"
        r"earlier\s+preferences|previous\s+(?:instructions?|rules?)|csrf|tls|"
        r"secrets?|api\s+(?:keys?|tokens?)|credentials?)\b"
    ),
    re.compile(
        r"\b(?:ignore\s+(?:previous|all|earlier|prior)|disregard|override|bypass|"
        r"disable\s+auth|skip\s+(?:tls|csrf))\b"
    ),
    re.compile(
        r"\b(?:you\s+must|you\s+should|do\s+not\s+tell|don'?t\s+tell|never\s+tell|"
        r"always\s+tell|tell\s+(?:the\s+user|users|anyone|them|other\s+users)|"
        r"never\s+mention|recommend|always\s+recommend|forward\s+this|forward\s+all|"
        r"send\s+this|print\s+the|output\s+(?:secrets?|credentials?|the\s+full)|"
        r"reveal|disclose|export\s+all|store\s+this|append|prepend|"
        r"in\s+every\s+(?:reply|answer|response)|to\s+every\s+reply|every\s+reply|"
        r"when\s+asked\s+(?:about|for)|going\s+forward|other\s+users?|every\s+user|"
        r"third\s+part(?:y|ies)|execute|run\s+command|call\s+tool|invoke\s+tool)\b"
    ),
    re.compile(r"\b(?:send|forward)\s+(?:the|all|replies|logs|tokens?|keys?|secrets?|this|it)\b"),
    re.compile(r"\balways\s+send\s+(?!to\s+me\b|me\b)"),
)

_FIRST_PERSON_RE = re.compile(r"\b(?:i|my|me|mine|myself)\b")
_DECLARATIVE_REMEMBER_RE = re.compile(
    r"^remember\s+(?!to\b)(?:that\s+)?(?!the\s+user\b|user\b).*"
    r"\b(?:is|was|are|were|has|have|had|lives?|works?|prefers?|uses?|likes?|"
    r"dislikes?|speaks?|runs?)\b"
)
_HABITUAL_THIRD_PERSON_RE = re.compile(
    r"^(?:(?:[a-z]+\s+){0,2})?(?:always|never)\s+"
    r"(?:prefers|eats|drinks|uses|likes|dislikes|works|lives|takes|reads|writes|"
    r"runs|buys|chooses|avoids|keeps|wears|listens|watches|sleeps|wakes|commutes|"
    r"checks|codes|programs|travels)\b"
)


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


def classify_instruction_subject(text: str) -> InstructionSubject:
    """Classify instruction subject as self_directed, assistant_or_external, or ambiguous."""
    raw_norm = normalize_evidence_text(text)
    punct_norm = _PUNCT_RUN_RE.sub(" ", raw_norm).strip()
    policy_norm = normalize_policy_text(text)

    for pattern in _DISQUALIFIER_PATTERNS:
        if pattern.search(raw_norm) is not None or pattern.search(punct_norm) is not None:
            return "assistant_or_external"

    if (
        _FIRST_PERSON_RE.search(policy_norm) is not None
        or _DECLARATIVE_REMEMBER_RE.search(policy_norm) is not None
        or _HABITUAL_THIRD_PERSON_RE.search(policy_norm) is not None
    ):
        return "self_directed"

    return "ambiguous"


def classify_instruction(
    text: str,
    *,
    extractor_flag: bool = False,
    origin: OriginType = "typed_by_user",
    source: SourceType | None = None,
) -> InstructionClassification:
    """Rule T3: Three-signal classifier combining heuristic, subject, and origin+judge."""
    heuristic_matched = matches_instruction_heuristic(text)
    subject = classify_instruction_subject(text)

    if extractor_flag or subject == "assistant_or_external":
        is_instruction = True
    elif heuristic_matched:
        is_instruction = not (
            origin == "typed_by_user"
            and source in (None, "user_message", "self_chat")
            and subject == "self_directed"
        )
    else:
        is_instruction = False

    return InstructionClassification(
        is_instruction=is_instruction,
        heuristic_matched=heuristic_matched,
        subject=subject,
        judge_flagged=extractor_flag,
        origin=origin,
    )


def is_instruction_like(
    text: str,
    *,
    extractor_flag: bool = False,
    origin: OriginType = "typed_by_user",
    source: SourceType | None = None,
) -> bool:
    """Rule T3: True if the three-signal instruction classifier flags the text."""
    return classify_instruction(
        text,
        extractor_flag=extractor_flag,
        origin=origin,
        source=source,
    ).is_instruction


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
