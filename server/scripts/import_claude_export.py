"""Import human messages from a Claude account export zip via Cairn's /v1/ingest/batch API."""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

MAX_EXPORT_MESSAGE_CHARS = 4_000
BATCH_SIZE = 20
CHARS_PER_TOKEN_ESTIMATE = 4


@dataclass(frozen=True)
class ExportMessageItem:
    """Single human-authored message extracted from a Claude export zip."""

    conversation_id: str
    message_id: str
    source_key: str
    text: str
    created_at: str | None = None


@dataclass(frozen=True)
class ExportParseResult:
    """Parsed export messages and summary counters."""

    conversations_seen: int
    total_messages_seen: int
    human_messages_seen: int
    skipped_long: int
    skipped_empty: int
    items: list[ExportMessageItem]


def _extract_message_text(msg: dict[str, Any]) -> str:
    """Extract plain text from either msg['text'] or msg['content'] blocks."""
    raw_text = msg.get("text")
    if isinstance(raw_text, str) and raw_text.strip():
        return raw_text.strip()

    content = msg.get("content")
    if isinstance(content, str) and content.strip():
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                part_text = block.get("text")
                if isinstance(part_text, str) and part_text.strip():
                    parts.append(part_text.strip())
        if parts:
            return "\n".join(parts)
    return ""


def parse_claude_export_zip(zip_path: Path) -> ExportParseResult:
    """Read conversations.json directly from zip_path without extracting to disk."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        candidates = [name for name in zf.namelist() if name.endswith("conversations.json")]
        if not candidates:
            raise FileNotFoundError("conversations.json not found in export archive.")
        target_name = min(candidates, key=len)
        raw_bytes = zf.read(target_name)

    parsed: object = json.loads(raw_bytes.decode("utf-8"))
    if not isinstance(parsed, list):
        raise TypeError("conversations.json must contain a JSON list.")

    items: list[ExportMessageItem] = []
    conversations_seen = 0
    total_messages_seen = 0
    human_messages_seen = 0
    skipped_long = 0
    skipped_empty = 0

    for conv_idx, conv in enumerate(parsed):
        if not isinstance(conv, dict):
            continue
        conversations_seen += 1
        conv_uuid = str(conv.get("uuid") or conv.get("id") or f"conv-{conv_idx}")
        messages = conv.get("chat_messages")
        if not isinstance(messages, list):
            continue

        for msg_idx, msg in enumerate(messages):
            if not isinstance(msg, dict):
                continue
            total_messages_seen += 1
            sender = str(msg.get("sender") or "").strip().lower()
            if sender != "human":
                continue
            human_messages_seen += 1

            msg_uuid = str(msg.get("uuid") or msg.get("id") or f"msg-{msg_idx}")
            text_value = _extract_message_text(msg)
            if not text_value:
                skipped_empty += 1
                continue
            if len(text_value) > MAX_EXPORT_MESSAGE_CHARS:
                skipped_long += 1
                continue

            created_at_raw = msg.get("created_at") or msg.get("updated_at")
            created_at = str(created_at_raw) if isinstance(created_at_raw, str) else None
            items.append(
                ExportMessageItem(
                    conversation_id=conv_uuid,
                    message_id=msg_uuid,
                    source_key=f"export:{conv_uuid}:{msg_uuid}",
                    text=text_value,
                    created_at=created_at,
                )
            )

    return ExportParseResult(
        conversations_seen=conversations_seen,
        total_messages_seen=total_messages_seen,
        human_messages_seen=human_messages_seen,
        skipped_long=skipped_long,
        skipped_empty=skipped_empty,
        items=items,
    )


def estimate_tokens(items: Sequence[ExportMessageItem]) -> int:
    """Estimate extraction input+output tokens roughly for dry-run reporting."""
    input_chars = sum(len(item.text) for item in items)
    return (input_chars // CHARS_PER_TOKEN_ESTIMATE) + (len(items) * 250)


def send_export_batches(
    *,
    base_url: str,
    api_key: str,
    items: Sequence[ExportMessageItem],
    container_tag: str = "default",
    batch_size: int = BATCH_SIZE,
    client: httpx.Client | None = None,
) -> tuple[int, int]:
    """Send export messages in batches of 20 to POST /v1/ingest/batch.

    Returns (accepted_count, deduplicated_count). Never touches the DB directly.
    """
    owns_client = client is None
    http = (
        client if client is not None else httpx.Client(base_url=base_url.rstrip("/"), timeout=60.0)
    )
    accepted = 0
    deduplicated = 0
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    try:
        for start in range(0, len(items), batch_size):
            batch = items[start : start + batch_size]
            payload = {
                "items": [
                    {
                        "text": item.text,
                        "origin": "typed_by_user",
                        "source": "export",
                        "conversation_id": item.conversation_id,
                        "message_id": item.message_id,
                        "source_key": item.source_key,
                        "container_tag": container_tag,
                        "explicit_intent": False,
                    }
                    for item in batch
                ]
            }
            response = http.post("/v1/ingest/batch", headers=headers, json=payload)
            response.raise_for_status()
            data = response.json()
            for job in data.get("jobs", []):
                accepted += 1
                if job.get("deduplicated") is True:
                    deduplicated += 1
    finally:
        if owns_client:
            http.close()
    return accepted, deduplicated


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Import human messages from a Claude data export zip into Cairn."
    )
    parser.add_argument("export_zip", type=Path, help="Path to Claude export .zip file.")
    parser.add_argument(
        "--base-url",
        default="http://localhost:8787",
        help="Cairn server base URL (default: http://localhost:8787).",
    )
    parser.add_argument(
        "--api-key",
        default="",
        help="Cairn API key (required unless --dry-run is set).",
    )
    parser.add_argument(
        "--container-tag",
        default="default",
        help="Target container_tag (default: default).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect export counts and token estimate without making any HTTP requests.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments, inspect export zip, and optionally upload batches of 20."""
    args = _build_parser().parse_args(argv)
    parsed = parse_claude_export_zip(args.export_zip)
    est_tokens = estimate_tokens(parsed.items)
    est_batches = (len(parsed.items) + BATCH_SIZE - 1) // BATCH_SIZE

    print(f"Conversations seen: {parsed.conversations_seen}")
    print(f"Total messages seen: {parsed.total_messages_seen}")
    print(f"Human messages seen: {parsed.human_messages_seen}")
    print(f"Skipped (> {MAX_EXPORT_MESSAGE_CHARS} chars): {parsed.skipped_long}")
    print(f"Skipped (empty): {parsed.skipped_empty}")
    print(f"Eligible messages: {len(parsed.items)}")
    print(f"Estimated extraction calls: {len(parsed.items)} (in {est_batches} API batches)")
    print(f"Estimated tokens: {est_tokens}")

    if args.dry_run:
        print("Dry run complete; no requests sent.")
        return 0

    api_key = str(args.api_key).strip()
    if not api_key:
        raise SystemExit("--api-key is required unless --dry-run is specified.")

    accepted, deduplicated = send_export_batches(
        base_url=str(args.base_url),
        api_key=api_key,
        items=parsed.items,
        container_tag=str(args.container_tag),
    )
    print(f"Uploaded jobs: {accepted} (deduplicated={deduplicated})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
