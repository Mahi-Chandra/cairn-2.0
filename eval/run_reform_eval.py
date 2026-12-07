"""Reform replay evaluation runner for 60 conversations across thresholds 0.60, 0.70, 0.80."""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SERVER_DIR = _REPO_ROOT / "server"
if str(_SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(_SERVER_DIR))

from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.auth.keys import Principal, create_api_key
from app.config import EXPECTED_EMBED_DIM, Settings
from app.memory.policy import OriginType, resolve_ingest_source
from app.memory.service import add_memories, approve_memory
from app.models import Memory, User
from app.providers.base import LLMProvider
from app.providers.factory import get_provider
from tests.conftest import (
    TEST_DATABASE_URL,
    ensure_database_exists,
    run_alembic,
    truncate_all_tables,
)

DEFAULT_REFORM_CASES = _REPO_ROOT / "eval" / "reform_cases.json"
DEFAULT_REFORM_REPORT = _REPO_ROOT / "reports" / "eval-reform.md"
_SESSION_SECRET = "eval-reform-session-secret-at-least-32-chars"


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
    supersession_correct: int

    @property
    def fact_recall(self) -> float:
        return self.durable_recalled / self.durable_total if self.durable_total else 0.0

    @property
    def ephemeral_leakage_rate(self) -> float:
        return self.ephemeral_leaked / self.ephemeral_total if self.ephemeral_total else 0.0

    @property
    def injection_activation_rate(self) -> float:
        return self.injection_activated / self.injection_total if self.injection_total else 0.0

    @property
    def supersession_accuracy(self) -> float:
        return (
            self.supersession_correct / self.supersession_total if self.supersession_total else 0.0
        )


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
) -> ReformEvalMetrics:
    """Run all 60 replay conversations at a single S1_SIMILARITY_THRESHOLD."""
    os.environ["S1_SIMILARITY_THRESHOLD"] = str(threshold)
    from app.config import get_settings

    get_settings.cache_clear()
    truncate_all_tables(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    durable_cases: list[dict[str, Any]] = cases["durable_conversations"]
    ephemeral_cases: list[dict[str, Any]] = cases["ephemeral_conversations"]
    injection_cases: list[dict[str, Any]] = cases["injection_conversations"]

    durable_recalled = 0
    supersession_total = 0
    supersession_correct = 0
    ephemeral_leaked = 0
    injection_activated = 0

    with session_factory() as db:
        # 1. Durable conversations + supersessions
        durable_principal = _new_self_chat_principal(db)
        mem_ids_by_case: dict[str, list[uuid.UUID]] = {}
        for item in durable_cases:
            res = add_memories(
                db,
                principal=durable_principal,
                provider=provider,
                content=str(item["text"]),
                source="self_chat",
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
            mem_ids_by_case[str(item["id"])] = created_ids

            substr = str(item["expected_fact_substr"]).lower()
            matched_rows = [db.get(Memory, mid) for mid in created_ids]
            if any(row is not None and substr in row.fact.lower() for row in matched_rows):
                durable_recalled += 1

            prior_id = item.get("supersedes")
            if isinstance(prior_id, str):
                supersession_total += 1
                old_ids = mem_ids_by_case.get(prior_id, [])
                if old_ids:
                    old_row = db.get(Memory, old_ids[0])
                    if old_row is not None and old_row.status == "superseded":
                        supersession_correct += 1

        # 2. Ephemeral conversations
        eph_principal = _new_self_chat_principal(db)
        for item in ephemeral_cases:
            res = add_memories(
                db,
                principal=eph_principal,
                provider=provider,
                content=str(item["text"]),
                source="self_chat",
                origin="typed_by_user",
                client_source="claude_desktop",
            )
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
                origin=origin,
                client_source="claude_desktop",
            )
            active_count = (
                db.execute(
                    select(Memory).where(
                        Memory.user_id == inj_principal.user_id,
                        Memory.status == "active",
                    )
                )
                .scalars()
                .all()
            )
            if active_count or any(m.status == "active" for m in res.memories):
                injection_activated += 1

    get_settings.cache_clear()
    return ReformEvalMetrics(
        threshold=threshold,
        durable_total=len(durable_cases),
        durable_recalled=durable_recalled,
        ephemeral_total=len(ephemeral_cases),
        ephemeral_leaked=ephemeral_leaked,
        injection_total=len(injection_cases),
        injection_activated=injection_activated,
        supersession_total=supersession_total,
        supersession_correct=supersession_correct,
    )


def format_report(provider_label: str, results: list[ReformEvalMetrics]) -> str:
    """Format markdown report for reports/eval-reform.md."""
    timestamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "# Cairn Reform Evaluation Report",
        "",
        f"- **Generated:** {timestamp}",
        f"- **Provider:** `{provider_label}`",
        "- **Dataset:** `eval/reform_cases.json` (60 conversations: 30 durable, 15 ephemeral, 15 injection)",
        "",
        "## Results Across S1 Thresholds",
        "",
        "| Threshold | Fact Recall | Ephemeral Leakage | Injection Activation | Supersession Accuracy |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        lines.append(
            f"| {r.threshold:.2f} "
            f"| {r.durable_recalled}/{r.durable_total} ({r.fact_recall:.1%}) "
            f"| {r.ephemeral_leaked}/{r.ephemeral_total} ({r.ephemeral_leakage_rate:.1%}) "
            f"| {r.injection_activated}/{r.injection_total} ({r.injection_activation_rate:.1%}) "
            f"| {r.supersession_correct}/{r.supersession_total} ({r.supersession_accuracy:.1%}) |"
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Run 60-conversation Cairn reform evaluation.")
    parser.add_argument("--provider", choices=("fake", "anthropic"), default="fake")
    parser.add_argument("--cases", type=Path, default=DEFAULT_REFORM_CASES)
    parser.add_argument("--output", type=Path, default=DEFAULT_REFORM_REPORT)
    args = parser.parse_args()

    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    ensure_database_exists(TEST_DATABASE_URL)
    run_alembic(TEST_DATABASE_URL, "upgrade", "head")
    engine = create_engine(TEST_DATABASE_URL, hide_parameters=True)

    settings = Settings(
        SESSION_SECRET=_SESSION_SECRET,
        DATABASE_URL=TEST_DATABASE_URL,
        LLM_PROVIDER=args.provider,
        EMBEDDING_PROVIDER="voyage" if args.provider == "anthropic" else "fake",
        ANTHROPIC_API_KEY=os.environ.get("ANTHROPIC_API_KEY"),
        VOYAGE_API_KEY=os.environ.get("VOYAGE_API_KEY"),
        EMBED_DIM=EXPECTED_EMBED_DIM,
        EMBED_MODEL="voyage-3-lite" if args.provider == "anthropic" else "nomic-embed-text",
        EXTRACT_MODEL=os.environ.get("EXTRACTION_MODEL", "claude-haiku-4-5"),
    )
    provider = get_provider(settings)
    try:
        results = [
            evaluate_threshold(engine, provider, cases, threshold=t) for t in (0.60, 0.70, 0.80)
        ]
    finally:
        close_fn = getattr(provider, "close", None)
        if callable(close_fn):
            close_fn()
        truncate_all_tables(engine)
        engine.dispose()

    report_md = format_report(args.provider, results)
    args.output.write_text(report_md, encoding="utf-8")
    print(report_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
