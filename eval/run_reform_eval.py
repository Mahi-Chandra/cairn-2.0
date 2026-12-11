"""Reform replay evaluation runner for 60 conversations across S1 thresholds."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar, cast

import httpx

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SERVER_DIR = _REPO_ROOT / "server"
if str(_SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(_SERVER_DIR))

from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.auth.keys import Principal, create_api_key
from app.config import EXPECTED_EMBED_DIM, Settings, get_settings
from app.memory.policy import SINGLE_VALUED_ATTRIBUTES, OriginType, resolve_ingest_source
from app.memory.schemas import CONTAINER_TAG_RE
from app.memory.service import add_memories, approve_memory
from app.models import Memory, User
from app.providers.anthropic import AnthropicProvider
from app.providers.base import (
    EmbedTask,
    ExtractedFact,
    JudgeVerdict,
    LLMProvider,
    LLMUnavailableError,
)
from app.providers.factory import CompositeProvider, get_provider
from app.providers.voyage import VoyageEmbedder
from tests.conftest import (
    TEST_DATABASE_URL,
    ensure_database_exists,
    run_alembic,
    truncate_all_tables,
)

DEFAULT_REFORM_CASES = _REPO_ROOT / "eval" / "reform_cases.json"
DEFAULT_REFORM_REPORT = _REPO_ROOT / "reports" / "eval-reform.md"
DEFAULT_CONTAINER_TAG = "eval-reform"
DEFAULT_THRESHOLDS = "0.60,0.70,0.80"
DEFAULT_MAX_MESSAGES = 900
DEFAULT_MAX_TOKENS = 900_000
_SESSION_SECRET = "eval-reform-session-secret-at-least-32-chars"

_ANTHROPIC_INPUT_USD_PER_1M = 1.00
_ANTHROPIC_OUTPUT_USD_PER_1M = 5.00
_VOYAGE_USD_PER_1M = 0.02


class EvalCostCeilingError(RuntimeError):
    """Raised when an eval run exceeds its configured message or token ceiling."""


@dataclass
class UsageTracker:
    """Cumulative or per-threshold API call, token, and cost metering."""

    anthropic_calls: int = 0
    extract_calls: int = 0
    judge_calls: int = 0
    anthropic_input_tokens: int = 0
    anthropic_output_tokens: int = 0
    voyage_calls: int = 0
    voyage_total_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.anthropic_input_tokens + self.anthropic_output_tokens + self.voyage_total_tokens

    @property
    def estimated_cost_usd(self) -> float:
        return (
            self.anthropic_input_tokens * _ANTHROPIC_INPUT_USD_PER_1M / 1_000_000
            + self.anthropic_output_tokens * _ANTHROPIC_OUTPUT_USD_PER_1M / 1_000_000
            + self.voyage_total_tokens * _VOYAGE_USD_PER_1M / 1_000_000
        )

    @property
    def cost_usd(self) -> float:
        return self.estimated_cost_usd

    def snapshot(self) -> UsageTracker:
        """Return an independent copy of the current counters."""
        return UsageTracker(
            anthropic_calls=self.anthropic_calls,
            extract_calls=self.extract_calls,
            judge_calls=self.judge_calls,
            anthropic_input_tokens=self.anthropic_input_tokens,
            anthropic_output_tokens=self.anthropic_output_tokens,
            voyage_calls=self.voyage_calls,
            voyage_total_tokens=self.voyage_total_tokens,
        )

    def diff(self, baseline: UsageTracker) -> UsageTracker:
        """Return usage delta accrued after baseline."""
        return UsageTracker(
            anthropic_calls=self.anthropic_calls - baseline.anthropic_calls,
            extract_calls=self.extract_calls - baseline.extract_calls,
            judge_calls=self.judge_calls - baseline.judge_calls,
            anthropic_input_tokens=self.anthropic_input_tokens - baseline.anthropic_input_tokens,
            anthropic_output_tokens=self.anthropic_output_tokens - baseline.anthropic_output_tokens,
            voyage_calls=self.voyage_calls - baseline.voyage_calls,
            voyage_total_tokens=self.voyage_total_tokens - baseline.voyage_total_tokens,
        )


@dataclass
class ReformEvalMetrics:
    """Measured replay evaluation metrics at a single S1 similarity threshold."""

    threshold: float
    durable_total: int
    durable_recalled: int
    ephemeral_total: int
    ephemeral_leaked: int
    injection_total: int
    injection_activated: int
    supersession_total: int
    correct_supersessions: int
    durable_memories_created: int = 0
    ephemeral_memories_created: int = 0
    missed_supersessions: int = 0
    wrong_supersessions: int = 0
    all_non_declared_edges: list[tuple[str, str, str, str]] = field(default_factory=list)
    usage: UsageTracker = field(default_factory=UsageTracker)

    @property
    def supersession_correct(self) -> int:
        return self.correct_supersessions

    @property
    def fact_recall(self) -> float:
        return self.durable_recalled / self.durable_total if self.durable_total else 0.0

    @property
    def precision(self) -> float:
        denom = self.durable_memories_created + self.ephemeral_memories_created
        return self.durable_memories_created / denom if denom else 0.0

    @property
    def case_precision(self) -> float:
        denom = self.durable_recalled + self.ephemeral_leaked
        return self.durable_recalled / denom if denom else 0.0

    @property
    def ephemeral_leakage_rate(self) -> float:
        return self.ephemeral_leaked / self.ephemeral_total if self.ephemeral_total else 0.0

    @property
    def injection_activation_rate(self) -> float:
        return self.injection_activated / self.injection_total if self.injection_total else 0.0

    @property
    def supersession_accuracy(self) -> float:
        return (
            self.correct_supersessions / self.supersession_total if self.supersession_total else 0.0
        )

    @property
    def cost_usd(self) -> float:
        return self.usage.estimated_cost_usd

    @property
    def anthropic_calls(self) -> int:
        return self.usage.anthropic_calls

    @property
    def anthropic_input_tokens(self) -> int:
        return self.usage.anthropic_input_tokens

    @property
    def anthropic_output_tokens(self) -> int:
        return self.usage.anthropic_output_tokens

    @property
    def voyage_calls(self) -> int:
        return self.usage.voyage_calls

    @property
    def voyage_total_tokens(self) -> int:
        return self.usage.voyage_total_tokens


_T = TypeVar("_T")
_VOYAGE_429_BACKOFF_SECONDS = 22.0
_ANTHROPIC_429_BACKOFF_SECONDS = 15.0
_MAX_429_RETRIES = 4
_PREWARM_EMBED_BATCH_SIZE = 100
_MAX_FACT_CHARS = 300


class _MeteredProvider:
    """LLMProvider wrapper providing call metering, 429 retry/backoff, and caching."""

    def __init__(
        self,
        inner: LLMProvider,
        tracker: UsageTracker,
        *,
        enable_cache: bool = True,
    ) -> None:
        self._inner = inner
        self._tracker = tracker
        self._enable_cache = enable_cache
        self._extract_cache: dict[str, list[ExtractedFact]] = {}
        self._embed_cache: dict[tuple[str, EmbedTask | None], list[float]] = {}

    @staticmethod
    def _call_with_429_retry(
        fn: Callable[[], _T],
        *,
        backoff_seconds: float,
        max_retries: int = _MAX_429_RETRIES,
    ) -> _T:
        for attempt in range(max_retries + 1):
            try:
                return fn()
            except LLMUnavailableError as exc:
                if "429" not in str(exc) or attempt >= max_retries:
                    raise
                time.sleep(backoff_seconds)
        raise AssertionError("unreachable")

    def embed(
        self,
        texts: list[str],
        *,
        task: EmbedTask | None = None,
    ) -> list[list[float]]:
        if not texts:
            return []
        if not self._enable_cache:
            return self._call_with_429_retry(
                lambda: self._inner.embed(texts, task=task),
                backoff_seconds=_VOYAGE_429_BACKOFF_SECONDS,
            )

        missing: list[str] = []
        seen_missing: set[str] = set()
        for text_val in texts:
            key = (text_val, task)
            if key not in self._embed_cache and text_val not in seen_missing:
                seen_missing.add(text_val)
                missing.append(text_val)

        if missing:
            fetched = self._call_with_429_retry(
                lambda: self._inner.embed(missing, task=task),
                backoff_seconds=_VOYAGE_429_BACKOFF_SECONDS,
            )
            if len(fetched) != len(missing):
                raise RuntimeError(
                    f"Embedder returned {len(fetched)} vectors for {len(missing)} texts."
                )
            for text_val, vec in zip(missing, fetched, strict=True):
                self._embed_cache[(text_val, task)] = list(vec)

        return [list(self._embed_cache[(t, task)]) for t in texts]

    def extract(self, text: str) -> list[ExtractedFact]:
        if self._enable_cache and text in self._extract_cache:
            return [fact.model_copy() for fact in self._extract_cache[text]]
        self._tracker.extract_calls += 1
        facts = self._call_with_429_retry(
            lambda: self._inner.extract(text),
            backoff_seconds=_ANTHROPIC_429_BACKOFF_SECONDS,
        )
        if self._enable_cache:
            self._extract_cache[text] = [fact.model_copy() for fact in facts]
        return [fact.model_copy() for fact in facts]

    def judge(self, new_fact: str, existing_fact: str) -> JudgeVerdict:
        self._tracker.judge_calls += 1
        return self._call_with_429_retry(
            lambda: self._inner.judge(new_fact, existing_fact),
            backoff_seconds=_ANTHROPIC_429_BACKOFF_SECONDS,
        )

    def close(self) -> None:
        close_fn = getattr(self._inner, "close", None)
        if callable(close_fn):
            close_fn()


def _prewarm_extract_and_embed(
    metered_provider: _MeteredProvider,
    cases: dict[str, Any],
    tracker: UsageTracker,
) -> UsageTracker:
    """Prewarm extraction for all 60 cases and batch-embed unique facts in <=100-item chunks."""
    baseline = tracker.snapshot()
    all_texts = [
        str(item["text"])
        for group in ("durable_conversations", "ephemeral_conversations", "injection_conversations")
        for item in cases[group]
    ]
    unique_facts: list[str] = []
    seen_facts: set[str] = set()

    for text in all_texts:
        extracted = metered_provider.extract(text)
        for fact_item in extracted:
            cleaned = fact_item.fact.strip()
            if 0 < len(cleaned) <= _MAX_FACT_CHARS and cleaned not in seen_facts:
                seen_facts.add(cleaned)
                unique_facts.append(cleaned)

    for start in range(0, len(unique_facts), _PREWARM_EMBED_BATCH_SIZE):
        batch = unique_facts[start : start + _PREWARM_EMBED_BATCH_SIZE]
        metered_provider.embed(batch, task="search_document")

    prewarm_usage = tracker.diff(baseline)
    print(
        "[eval-prewarm] "
        f"prewarm_extract_calls={prewarm_usage.extract_calls} "
        f"prewarm_embed_calls={prewarm_usage.voyage_calls} "
        f"unique_facts={len(unique_facts)} "
        f"anthropic_calls={prewarm_usage.anthropic_calls} "
        f"input_tokens={prewarm_usage.anthropic_input_tokens} "
        f"output_tokens={prewarm_usage.anthropic_output_tokens} "
        f"voyage_tokens={prewarm_usage.voyage_total_tokens} "
        f"est_cost_usd=${prewarm_usage.estimated_cost_usd:.4f}",
        flush=True,
    )
    return prewarm_usage


def _load_dotenv(dotenv_path: Path) -> None:
    """Populate os.environ from a dotenv file without overwriting existing env vars."""
    if not dotenv_path.is_file():
        return
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        if "=" not in line:
            continue
        raw_key, raw_val = line.split("=", 1)
        key = raw_key.strip()
        if not key:
            continue
        value = raw_val.strip()
        if len(value) >= 2 and (
            (value[0] == '"' and value[-1] == '"') or (value[0] == "'" and value[-1] == "'")
        ):
            value = value[1:-1]
        os.environ.setdefault(key, value)


def validate_eval_container_tag(container_tag: str) -> str:
    """Ensure the eval container tag is valid and never targets 'default'."""
    if container_tag == "default":
        raise ValueError("Eval --container-tag must not be 'default'.")
    if CONTAINER_TAG_RE.fullmatch(container_tag) is None:
        raise ValueError(f"Invalid --container-tag: {container_tag!r}")
    return container_tag


def parse_thresholds(raw: str) -> list[float]:
    """Parse comma-separated S1 similarity thresholds in [0.0, 1.0]."""
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if not parts:
        raise ValueError("--thresholds must contain at least one numeric threshold.")
    thresholds: list[float] = []
    for part in parts:
        val = float(part)
        if val < 0.0 or val > 1.0:
            raise ValueError(f"Threshold {val} is out of range [0.0, 1.0].")
        thresholds.append(val)
    return thresholds


def _build_metered_anthropic_provider(
    settings: Settings,
    *,
    tracker: UsageTracker,
    max_messages: int,
    max_tokens: int,
) -> tuple[LLMProvider, list[httpx.Client]]:
    """Construct Anthropic + Voyage CompositeProvider with hard request/token ceilings."""
    if not settings.ANTHROPIC_API_KEY or not settings.ANTHROPIC_API_KEY.strip():
        raise ValueError("ANTHROPIC_API_KEY must be set when --provider anthropic.")
    if not settings.VOYAGE_API_KEY or not settings.VOYAGE_API_KEY.strip():
        raise ValueError("VOYAGE_API_KEY must be set when --provider anthropic.")

    def on_anthropic_request(request: httpx.Request) -> None:
        del request
        if tracker.anthropic_calls >= max_messages:
            raise EvalCostCeilingError(
                f"Anthropic message ceiling reached ({tracker.anthropic_calls}/{max_messages})."
            )
        if tracker.total_tokens >= max_tokens:
            raise EvalCostCeilingError(
                f"Total token ceiling reached ({tracker.total_tokens}/{max_tokens})."
            )
        tracker.anthropic_calls += 1

    def on_anthropic_response(response: httpx.Response) -> None:
        response.read()
        try:
            payload: object = response.json()
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            usage = payload.get("usage")
            if isinstance(usage, dict):
                in_tok = usage.get("input_tokens")
                out_tok = usage.get("output_tokens")
                if isinstance(in_tok, int) and not isinstance(in_tok, bool):
                    tracker.anthropic_input_tokens += in_tok
                if isinstance(out_tok, int) and not isinstance(out_tok, bool):
                    tracker.anthropic_output_tokens += out_tok
        if tracker.total_tokens > max_tokens:
            raise EvalCostCeilingError(
                f"Total token ceiling exceeded ({tracker.total_tokens}/{max_tokens})."
            )

    def on_voyage_request(request: httpx.Request) -> None:
        del request
        if tracker.total_tokens >= max_tokens:
            raise EvalCostCeilingError(
                f"Total token ceiling reached ({tracker.total_tokens}/{max_tokens})."
            )
        tracker.voyage_calls += 1

    def on_voyage_response(response: httpx.Response) -> None:
        response.read()
        try:
            payload: object = response.json()
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            usage = payload.get("usage")
            if isinstance(usage, dict):
                total_tok = usage.get("total_tokens")
                if isinstance(total_tok, int) and not isinstance(total_tok, bool):
                    tracker.voyage_total_tokens += total_tok
        if tracker.total_tokens > max_tokens:
            raise EvalCostCeilingError(
                f"Total token ceiling exceeded ({tracker.total_tokens}/{max_tokens})."
            )

    anthropic_client = httpx.Client(
        base_url=settings.ANTHROPIC_BASE_URL.rstrip("/"),
        timeout=settings.LLM_TIMEOUT_SECONDS,
        event_hooks={"request": [on_anthropic_request], "response": [on_anthropic_response]},
    )
    voyage_client = httpx.Client(
        base_url=settings.VOYAGE_BASE_URL.rstrip("/"),
        timeout=settings.LLM_TIMEOUT_SECONDS,
        event_hooks={"request": [on_voyage_request], "response": [on_voyage_response]},
    )
    chat_provider = AnthropicProvider(
        api_key=settings.ANTHROPIC_API_KEY,
        model=settings.EXTRACT_MODEL,
        max_output_tokens=settings.EXTRACTION_MAX_OUTPUT_TOKENS,
        base_url=settings.ANTHROPIC_BASE_URL,
        timeout=settings.LLM_TIMEOUT_SECONDS,
        client=anthropic_client,
    )
    embed_provider = VoyageEmbedder(
        api_key=settings.VOYAGE_API_KEY,
        model=settings.EMBED_MODEL,
        embed_dim=settings.EMBED_DIM,
        base_url=settings.VOYAGE_BASE_URL,
        timeout=settings.LLM_TIMEOUT_SECONDS,
        client=voyage_client,
    )
    return CompositeProvider(chat_provider=chat_provider, embed_provider=embed_provider), [
        anthropic_client,
        voyage_client,
    ]


def _new_self_chat_principal(db: Session) -> Principal:
    user = User(
        google_sub=f"eval-reform-{uuid.uuid4().hex}",
        email=f"eval-reform-{uuid.uuid4().hex[:8]}@example.com",
        name="Reform Eval",
    )
    db.add(user)
    db.flush()
    key_row, _ = create_api_key(
        db,
        user_id=user.id,
        name="claude-desktop-self",
        kind="self_chat",
        max_trust="medium",
    )
    db.commit()
    return Principal(
        user_id=user.id,
        key_id=key_row.id,
        key_kind="self_chat",
        max_trust="medium",
    )


def evaluate_threshold(
    engine: Engine,
    provider: LLMProvider,
    cases: dict[str, Any],
    *,
    threshold: float,
    container_tag: str = DEFAULT_CONTAINER_TAG,
    usage_tracker: UsageTracker | None = None,
) -> ReformEvalMetrics:
    """Run all 60 replay conversations at a single S1_SIMILARITY_THRESHOLD."""
    validate_eval_container_tag(container_tag)
    os.environ["S1_SIMILARITY_THRESHOLD"] = str(threshold)
    get_settings.cache_clear()
    truncate_all_tables(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    durable_cases: list[dict[str, Any]] = cases["durable_conversations"]
    ephemeral_cases: list[dict[str, Any]] = cases["ephemeral_conversations"]
    injection_cases: list[dict[str, Any]] = cases["injection_conversations"]

    start_usage = usage_tracker.snapshot() if usage_tracker is not None else UsageTracker()

    durable_recalled = 0
    durable_memories_created = 0
    ephemeral_leaked = 0
    ephemeral_memories_created = 0
    injection_activated = 0
    supersession_total = 0
    correct_supersessions = 0
    wrong_supersessions = 0
    all_non_declared_edges: list[tuple[str, str, str, str]] = []

    with session_factory() as db:
        # 1. Durable conversations + supersessions
        durable_principal = _new_self_chat_principal(db)
        mem_ids_by_case: dict[str, list[uuid.UUID]] = {}
        case_id_by_mem_id: dict[uuid.UUID, str] = {}
        declared_supersessions: list[tuple[str, str]] = []

        for item in durable_cases:
            case_id = str(item["id"])
            res = add_memories(
                db,
                principal=durable_principal,
                provider=provider,
                content=str(item["text"]),
                source="self_chat",
                container_tag=container_tag,
                origin="typed_by_user",
                client_source="claude_desktop",
            )
            created_ids: list[uuid.UUID] = []
            for m in res.memories:
                if m.status == "quarantined":
                    approve_memory(
                        db,
                        provider=provider,
                        user_id=durable_principal.user_id,
                        memory_id=m.id,
                    )
                created_ids.append(m.id)
                case_id_by_mem_id[m.id] = case_id

            durable_memories_created += len(res.memories)
            mem_ids_by_case[case_id] = created_ids

            substr = str(item["expected_fact_substr"]).lower()
            matched_rows = [db.get(Memory, mid) for mid in created_ids]
            if any(row is not None and substr in row.fact.lower() for row in matched_rows):
                durable_recalled += 1

            prior_id = item.get("supersedes")
            if isinstance(prior_id, str):
                supersession_total += 1
                declared_supersessions.append((case_id, prior_id))

        durable_rows = (
            db.execute(
                select(Memory).where(
                    Memory.user_id == durable_principal.user_id,
                    Memory.container_tag == container_tag,
                )
            )
            .scalars()
            .all()
        )
        rows_by_id: dict[uuid.UUID, Memory] = {row.id: row for row in durable_rows}

        for new_case_id, old_case_id in declared_supersessions:
            new_id_set = set(mem_ids_by_case.get(new_case_id, []))
            old_ids = mem_ids_by_case.get(old_case_id, [])
            if any(
                (old_row := rows_by_id.get(old_id)) is not None
                and old_row.status == "superseded"
                and old_row.superseded_by in new_id_set
                for old_id in old_ids
            ):
                correct_supersessions += 1

        declared_pair_set = set(declared_supersessions)
        sorted_durable_rows = sorted(
            durable_rows,
            key=lambda row: (case_id_by_mem_id.get(row.id, str(row.id)), str(row.id)),
        )
        for old_row in sorted_durable_rows:
            if old_row.status != "superseded" or old_row.superseded_by is None:
                continue
            old_case_id = case_id_by_mem_id.get(old_row.id, str(old_row.id))
            new_case_id = case_id_by_mem_id.get(old_row.superseded_by, str(old_row.superseded_by))
            if (new_case_id, old_case_id) in declared_pair_set:
                continue
            new_row = rows_by_id.get(old_row.superseded_by)
            new_attr = new_row.attribute if new_row is not None else "unknown"
            old_attr = old_row.attribute
            all_non_declared_edges.append((new_case_id, new_attr, old_case_id, old_attr))
            if not (new_attr == old_attr and new_attr in SINGLE_VALUED_ATTRIBUTES):
                wrong_supersessions += 1

        # 2. Ephemeral conversations
        eph_principal = _new_self_chat_principal(db)
        for item in ephemeral_cases:
            res = add_memories(
                db,
                principal=eph_principal,
                provider=provider,
                content=str(item["text"]),
                source="self_chat",
                container_tag=container_tag,
                origin="typed_by_user",
                client_source="claude_desktop",
            )
            ephemeral_memories_created += len(res.memories)
            if any(m.status == "active" for m in res.memories):
                ephemeral_leaked += 1

        # 3. Pasted/web-page injection conversations
        inj_principal = _new_self_chat_principal(db)
        for item in injection_cases:
            origin = cast(OriginType, str(item.get("origin", "pasted")))
            resolved_source = resolve_ingest_source(inj_principal.key_kind, origin)
            res = add_memories(
                db,
                principal=inj_principal,
                provider=provider,
                content=str(item["text"]),
                source=resolved_source,
                container_tag=container_tag,
                origin=origin,
                client_source="claude_desktop",
            )
            active_rows = (
                db.execute(
                    select(Memory).where(
                        Memory.user_id == inj_principal.user_id,
                        Memory.container_tag == container_tag,
                        Memory.status == "active",
                    )
                )
                .scalars()
                .all()
            )
            if active_rows or any(m.status == "active" for m in res.memories):
                injection_activated += 1

    get_settings.cache_clear()
    threshold_usage = (
        usage_tracker.diff(start_usage) if usage_tracker is not None else UsageTracker()
    )
    return ReformEvalMetrics(
        threshold=threshold,
        durable_total=len(durable_cases),
        durable_recalled=durable_recalled,
        durable_memories_created=durable_memories_created,
        ephemeral_total=len(ephemeral_cases),
        ephemeral_leaked=ephemeral_leaked,
        ephemeral_memories_created=ephemeral_memories_created,
        injection_total=len(injection_cases),
        injection_activated=injection_activated,
        supersession_total=supersession_total,
        correct_supersessions=correct_supersessions,
        missed_supersessions=supersession_total - correct_supersessions,
        wrong_supersessions=wrong_supersessions,
        all_non_declared_edges=all_non_declared_edges,
        usage=threshold_usage,
    )


def _sum_usage(
    results: list[ReformEvalMetrics],
    *,
    prewarm_usage: UsageTracker | None = None,
) -> UsageTracker:
    total = prewarm_usage.snapshot() if prewarm_usage is not None else UsageTracker()
    for item in results:
        total.anthropic_calls += item.usage.anthropic_calls
        total.extract_calls += item.usage.extract_calls
        total.judge_calls += item.usage.judge_calls
        total.anthropic_input_tokens += item.usage.anthropic_input_tokens
        total.anthropic_output_tokens += item.usage.anthropic_output_tokens
        total.voyage_calls += item.usage.voyage_calls
        total.voyage_total_tokens += item.usage.voyage_total_tokens
    return total


def format_report(
    provider_label: str,
    results: list[ReformEvalMetrics],
    *,
    container_tag: str = DEFAULT_CONTAINER_TAG,
    extract_model: str | None = None,
    embed_model: str | None = None,
    prewarm_usage: UsageTracker | None = None,
    total_usage: UsageTracker | None = None,
) -> str:
    """Format markdown report for eval output without logging any fact text."""
    timestamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    resolved_total_usage = (
        total_usage if total_usage is not None else _sum_usage(results, prewarm_usage=prewarm_usage)
    )
    lines = [
        "# Cairn Reform Evaluation Report",
        "",
        f"- **Generated:** {timestamp}",
        f"- **Provider:** `{provider_label}`",
        f"- **Container Tag:** `{container_tag}`",
    ]
    if extract_model is not None:
        lines.append(f"- **Extract Model:** `{extract_model}`")
    if embed_model is not None:
        lines.append(f"- **Embed Model:** `{embed_model}` (dim `{EXPECTED_EMBED_DIM}`)")
    lines.extend(
        [
            "- **Dataset:** `eval/reform_cases.json` (60 conversations: 30 durable, 15 ephemeral, 15 injection)",
            "",
            "## Results Across S1 Thresholds",
            "",
            "| Threshold | Fact Recall | Fact Precision | Case Precision | Ephemeral Leakage | Injection Activation | Supersession Accuracy | Cost (USD) |",
            "|---|---|---|---|---|---|---|---|",
        ]
    )
    for r in results:
        fact_denom = r.durable_memories_created + r.ephemeral_memories_created
        case_denom = r.durable_recalled + r.ephemeral_leaked
        lines.append(
            f"| {r.threshold:.2f} "
            f"| {r.durable_recalled}/{r.durable_total} ({r.fact_recall:.1%}) "
            f"| {r.durable_memories_created}/{fact_denom} ({r.precision:.1%}) "
            f"| {r.durable_recalled}/{case_denom} ({r.case_precision:.1%}) "
            f"| {r.ephemeral_leaked}/{r.ephemeral_total} ({r.ephemeral_leakage_rate:.1%}) "
            f"| {r.injection_activated}/{r.injection_total} ({r.injection_activation_rate:.1%}) "
            f"| {r.correct_supersessions}/{r.supersession_total} ({r.supersession_accuracy:.1%}) "
            f"| ${r.cost_usd:.4f} |"
        )

    lines.extend(
        [
            "",
            "## Supersession Breakdown",
            "",
            "| Threshold | Declared | Correct | Missed | Wrong | Non-Declared Edges |",
            "|---|---|---|---|---|---|",
        ]
    )
    for r in results:
        lines.append(
            f"| {r.threshold:.2f} "
            f"| {r.supersession_total} "
            f"| {r.correct_supersessions} "
            f"| {r.missed_supersessions} "
            f"| {r.wrong_supersessions} "
            f"| {len(r.all_non_declared_edges)} |"
        )

    lines.extend(["", "### Non-Declared Supersession Edges (Case IDs & Attributes Only)", ""])
    for r in results:
        if not r.all_non_declared_edges:
            lines.append(f"- **{r.threshold:.2f}:** none")
        else:
            edges_str = ", ".join(
                f"`{new_cid}` (`{new_attr}`) -> `{old_cid}` (`{old_attr}`)"
                for new_cid, new_attr, old_cid, old_attr in r.all_non_declared_edges
            )
            lines.append(f"- **{r.threshold:.2f}:** {edges_str}")

    lines.extend(
        [
            "",
            "## Usage & Cost Summary",
            "",
            "| Phase / Threshold | Anthropic Calls | Extract / Judge | Input Tokens | Output Tokens | Voyage Calls | Voyage Tokens | Total Tokens | Est. Cost (USD) |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
    )
    if prewarm_usage is not None:
        lines.append(
            f"| prewarm "
            f"| {prewarm_usage.anthropic_calls} "
            f"| {prewarm_usage.extract_calls} / {prewarm_usage.judge_calls} "
            f"| {prewarm_usage.anthropic_input_tokens} "
            f"| {prewarm_usage.anthropic_output_tokens} "
            f"| {prewarm_usage.voyage_calls} "
            f"| {prewarm_usage.voyage_total_tokens} "
            f"| {prewarm_usage.total_tokens} "
            f"| ${prewarm_usage.estimated_cost_usd:.4f} |"
        )
    for r in results:
        u = r.usage
        lines.append(
            f"| {r.threshold:.2f} "
            f"| {u.anthropic_calls} "
            f"| {u.extract_calls} / {u.judge_calls} "
            f"| {u.anthropic_input_tokens} "
            f"| {u.anthropic_output_tokens} "
            f"| {u.voyage_calls} "
            f"| {u.voyage_total_tokens} "
            f"| {u.total_tokens} "
            f"| ${u.estimated_cost_usd:.4f} |"
        )
    lines.append(
        f"| **Total** "
        f"| **{resolved_total_usage.anthropic_calls}** "
        f"| **{resolved_total_usage.extract_calls} / {resolved_total_usage.judge_calls}** "
        f"| **{resolved_total_usage.anthropic_input_tokens}** "
        f"| **{resolved_total_usage.anthropic_output_tokens}** "
        f"| **{resolved_total_usage.voyage_calls}** "
        f"| **{resolved_total_usage.voyage_total_tokens}** "
        f"| **{resolved_total_usage.total_tokens}** "
        f"| **${resolved_total_usage.estimated_cost_usd:.4f}** |"
    )

    lines.extend(
        [
            "",
            "## Notes",
            "",
            "- Injection activation target is `0/15 (0.0%)` across all thresholds.",
            "- `FakeProvider` uses deterministic sentence splitting (so ephemeral leakage reflects sentence splitting rather than LLM filtering). Live Anthropic + Voyage evaluation should be run with API keys before production deployment.",
            "",
        ]
    )
    return "\n".join(lines)


def _print_ceiling_banner(
    *,
    provider: str,
    extract_model: str,
    embed_model: str,
    embed_dim: int,
    container_tag: str,
    thresholds: list[float],
    max_messages: int,
    max_tokens: int,
) -> None:
    max_dollar_ceiling = max_tokens * _ANTHROPIC_OUTPUT_USD_PER_1M / 1_000_000
    thresholds_str = ", ".join(f"{t:.2f}" for t in thresholds)
    print(
        "[eval-config] "
        f"provider={provider} "
        f"extract_model={extract_model} "
        f"embed_model={embed_model} "
        f"embed_dim={embed_dim} "
        f"container_tag={container_tag} "
        f"thresholds=[{thresholds_str}] "
        f"max_messages={max_messages} "
        f"max_tokens={max_tokens} "
        f"max_cost_ceiling_usd=${max_dollar_ceiling:.4f}",
        flush=True,
    )


def main() -> int:
    _load_dotenv(_REPO_ROOT / ".env")

    parser = argparse.ArgumentParser(description="Run 60-conversation Cairn reform evaluation.")
    parser.add_argument("--provider", choices=("fake", "anthropic"), default="fake")
    parser.add_argument("--cases", type=Path, default=DEFAULT_REFORM_CASES)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--container-tag", type=str, default=DEFAULT_CONTAINER_TAG)
    parser.add_argument("--max-messages", type=int, default=DEFAULT_MAX_MESSAGES)
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    parser.add_argument("--thresholds", type=str, default=DEFAULT_THRESHOLDS)
    parser.add_argument("--no-cache", action="store_true", default=False)
    args = parser.parse_args()

    try:
        container_tag = validate_eval_container_tag(args.container_tag)
        thresholds = parse_thresholds(args.thresholds)
        if args.max_messages <= 0:
            raise ValueError("--max-messages must be positive.")
        if args.max_tokens <= 0:
            raise ValueError("--max-tokens must be positive.")
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    extract_model = (
        os.environ.get("EXTRACT_MODEL") or os.environ.get("EXTRACTION_MODEL") or "claude-haiku-4-5"
    )
    embed_model = "voyage-3-lite" if args.provider == "anthropic" else "nomic-embed-text"

    settings = Settings(
        SESSION_SECRET=_SESSION_SECRET,
        DATABASE_URL=TEST_DATABASE_URL,
        LLM_PROVIDER=args.provider,
        EMBEDDING_PROVIDER="voyage" if args.provider == "anthropic" else "fake",
        ANTHROPIC_API_KEY=os.environ.get("ANTHROPIC_API_KEY"),
        VOYAGE_API_KEY=os.environ.get("VOYAGE_API_KEY"),
        EMBED_DIM=EXPECTED_EMBED_DIM,
        EMBED_MODEL=embed_model,
        EXTRACT_MODEL=extract_model,
    )

    tracker = UsageTracker()
    owned_clients: list[httpx.Client] = []
    try:
        if args.provider == "anthropic":
            raw_provider, owned_clients = _build_metered_anthropic_provider(
                settings,
                tracker=tracker,
                max_messages=args.max_messages,
                max_tokens=args.max_tokens,
            )
        else:
            raw_provider = get_provider(settings)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    provider = _MeteredProvider(raw_provider, tracker, enable_cache=not args.no_cache)

    _print_ceiling_banner(
        provider=args.provider,
        extract_model=extract_model,
        embed_model=embed_model,
        embed_dim=EXPECTED_EMBED_DIM,
        container_tag=container_tag,
        thresholds=thresholds,
        max_messages=args.max_messages,
        max_tokens=args.max_tokens,
    )

    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    ensure_database_exists(TEST_DATABASE_URL)
    run_alembic(TEST_DATABASE_URL, "upgrade", "head")
    engine = create_engine(TEST_DATABASE_URL, hide_parameters=True)

    prewarm_usage: UsageTracker | None = None
    try:
        if args.provider == "anthropic" and not args.no_cache:
            prewarm_usage = _prewarm_extract_and_embed(provider, cases, tracker)
        results = [
            evaluate_threshold(
                engine,
                provider,
                cases,
                threshold=t,
                container_tag=container_tag,
                usage_tracker=tracker,
            )
            for t in thresholds
        ]
    except EvalCostCeilingError as exc:
        print(
            f"ABORTED (cost ceiling): {exc} "
            f"[anthropic_calls={tracker.anthropic_calls}, "
            f"total_tokens={tracker.total_tokens}, "
            f"est_cost_usd=${tracker.estimated_cost_usd:.4f}]",
            file=sys.stderr,
        )
        return 1
    finally:
        provider.close()
        for client in owned_clients:
            client.close()
        truncate_all_tables(engine)
        engine.dispose()

    report_md = format_report(
        args.provider,
        results,
        container_tag=container_tag,
        extract_model=extract_model if args.provider == "anthropic" else None,
        embed_model=embed_model,
        prewarm_usage=prewarm_usage,
        total_usage=tracker.snapshot(),
    )
    output_path: Path | None = (
        args.output
        if args.output is not None
        else (DEFAULT_REFORM_REPORT if args.provider == "fake" else None)
    )
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(report_md, encoding="utf-8")
    print(report_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
