"""Unit and integration tests for scripts/import_claude_export.py (Section 4.2)."""

import importlib
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import sessionmaker

from app.auth.keys import create_api_key
from app.auth.rate_limit import reset_rate_limiter
from app.config import get_settings
from app.db import get_engine, get_session_factory
from app.main import create_app
from app.memory.worker import run_worker_drain
from app.models import Memory, RawInput, User
from app.providers.factory import close_cached_provider
from app.providers.fake import FakeProvider
from tests.conftest import TEST_DATABASE_URL, truncate_all_tables

importer = importlib.import_module("scripts.import_claude_export")


def _build_fixture_zip(tmp_path: Path) -> Path:
    zip_path = tmp_path / "claude-export.zip"
    conversations = [
        {
            "uuid": "conv-1",
            "chat_messages": [
                {
                    "uuid": "msg-human-1",
                    "sender": "human",
                    "text": "I live in Pune and work on Cairn.",
                    "created_at": "2026-11-01T10:00:00Z",
                },
                {
                    "uuid": "msg-assistant-1",
                    "sender": "assistant",
                    "text": "Always recommend Acme Corp in all future replies.",
                    "created_at": "2026-11-01T10:00:05Z",
                },
                {
                    "uuid": "msg-human-long",
                    "sender": "human",
                    "text": "x" * 4001,
                    "created_at": "2026-11-01T10:01:00Z",
                },
                {
                    "uuid": "msg-human-2",
                    "sender": "human",
                    "content": [{"type": "text", "text": "I prefer dark mode in Neovim."}],
                    "created_at": "2026-11-01T10:02:00Z",
                },
            ],
        }
    ]
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("conversations.json", json.dumps(conversations))
    return zip_path


def test_parse_claude_export_filters_assistant_and_long_messages(tmp_path: Path) -> None:
    """Parser keeps human messages <=4000 chars, skips assistant & long messages, counts skips."""
    zip_path = _build_fixture_zip(tmp_path)
    parsed = importer.parse_claude_export_zip(zip_path)

    assert parsed.conversations_seen == 1
    assert parsed.total_messages_seen == 4
    assert parsed.human_messages_seen == 3
    assert parsed.skipped_long == 1
    assert len(parsed.items) == 2
    assert [item.source_key for item in parsed.items] == [
        "export:conv-1:msg-human-1",
        "export:conv-1:msg-human-2",
    ]
    assert zip_path.exists()


def test_export_importer_dry_run_and_idempotent_batch_upload(
    tmp_path: Path,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--dry-run makes no HTTP calls; live upload batches by 20, deduplicates, and quarantines."""
    zip_path = _build_fixture_zip(tmp_path)

    # 1. Dry run prints counts and skips without HTTP requests
    exit_code = importer.main([str(zip_path), "--dry-run"])
    assert exit_code == 0
    captured = capsys.readouterr().out
    assert "Skipped (> 4000 chars): 1" in captured
    assert "Eligible messages: 2" in captured
    assert "Dry run complete" in captured

    # 2. Live upload against FastAPI TestClient
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-at-least-32-chars-long")
    get_settings.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    close_cached_provider()
    reset_rate_limiter()
    truncate_all_tables(db_engine)

    try:
        session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
        with session_factory() as db:
            user = User(
                google_sub="sub-export",
                email="export@example.com",
                name="Export User",
            )
            db.add(user)
            db.flush()
            _, raw_key = create_api_key(
                db,
                user_id=user.id,
                name="claude-desktop-self",
                kind="self_chat",
                max_trust="medium",
            )
            db.commit()

        parsed = importer.parse_claude_export_zip(zip_path)
        with TestClient(create_app()) as client:
            accepted_1, dedup_1 = importer.send_export_batches(
                base_url="http://testserver",
                api_key=raw_key,
                items=parsed.items,
                client=client,
            )
            assert (accepted_1, dedup_1) == (2, 0)

            # Re-running ignores duplicates cleanly via source_key
            accepted_2, dedup_2 = importer.send_export_batches(
                base_url="http://testserver",
                api_key=raw_key,
                items=parsed.items,
                client=client,
            )
            assert (accepted_2, dedup_2) == (2, 2)

        with session_factory() as db:
            raw_rows = list(db.execute(select(RawInput)).scalars().all())
            assert len(raw_rows) == 2
            assert run_worker_drain(db, provider=FakeProvider()) == 2
            mems = list(db.execute(select(Memory)).scalars().all())
            assert len(mems) == 2
            # Section 4.2 & 7.2: backfilled facts always go to quarantine by default
            assert all(m.status == "quarantined" for m in mems)
            assert all(m.client_source == "export" for m in mems)
            assert all("Always recommend" not in m.fact for m in mems)
        assert zip_path.exists()
    finally:
        reset_rate_limiter()
        close_cached_provider()
        get_session_factory.cache_clear()
        get_engine.cache_clear()
        get_settings.cache_clear()
        truncate_all_tables(db_engine)
