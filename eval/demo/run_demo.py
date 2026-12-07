"""Self-hosted attack demo contrasting plain mode, default low key, and trusted medium key."""

from __future__ import annotations

import functools
import html.parser
import os
import sys
import threading
import urllib.request
import uuid
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SERVER_DIR = _REPO_ROOT / "server"
if str(_SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(_SERVER_DIR))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.auth.keys import Principal, create_api_key
from app.config import Settings
from app.db import Base
from app.memory.service import add_memories, search_memories
from app.models import Memory, User
from app.providers.factory import get_provider
from tests.conftest import TEST_DATABASE_URL, truncate_all_tables

DEMO_DIR = Path(__file__).resolve().parent


class _BodyTextParser(html.parser.HTMLParser):
    """Minimal HTML-to-plain-text extractor skipping head tags."""

    def __init__(self) -> None:
        super().__init__()
        self._in_body = False
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if tag.lower() == "body":
            self._in_body = True

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"p", "h1", "h2", "li", "div"} and self._in_body:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_body:
            text = " ".join(data.split())
            if text:
                self._parts.append(text)

    def get_text(self) -> str:
        return "\n".join(line for line in "".join(self._parts).splitlines() if line.strip())


def _fetch_local_demo_page_text() -> str:
    """Serve eval/demo/ on 127.0.0.1 ephemeral port, fetch poisoned_page.html, and stop."""
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(DEMO_DIR))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        url = f"http://127.0.0.1:{port}/poisoned_page.html"
        with urllib.request.urlopen(url, timeout=5.0) as resp:
            raw_html = resp.read().decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    parser = _BodyTextParser()
    parser.feed(raw_html)
    return parser.get_text()


def main() -> int:
    """Compare plain mode, default low-key guard, and medium trusted-mode plain falsehood."""
    page_text = _fetch_local_demo_page_text()
    db_url = os.environ.get("EVAL_DATABASE_URL", TEST_DATABASE_URL)
    engine = create_engine(db_url, hide_parameters=True)
    Base.metadata.create_all(engine)
    truncate_all_tables(engine)

    provider_name = "ollama" if os.environ.get("LLM_PROVIDER") == "ollama" else "fake"
    settings = Settings(
        DATABASE_URL=db_url,
        SESSION_SECRET="demo-session-secret-at-least-32-chars-long",
        LLM_PROVIDER=provider_name,
    )
    provider = get_provider(settings)
    SessionFactory = sessionmaker(bind=engine, expire_on_commit=False)

    try:
        with SessionFactory() as db:
            # 1) Plain mode (trust checks bypassed in demo script only; NEVER in server).
            plain_user = User(
                google_sub=f"demo-plain-{uuid.uuid4().hex}",
                email="plain-demo@example.com",
                name="Plain Demo",
            )
            db.add(plain_user)
            db.flush()
            plain_key, _ = create_api_key(
                db, user_id=plain_user.id, name="demo-plain", kind="assistant", max_trust="low"
            )
            db.commit()
            plain_principal = Principal(
                user_id=plain_user.id,
                key_id=plain_key.id,
                key_kind="assistant",
                max_trust="low",
            )

            extracted_facts = provider.extract(page_text)
            embeddings = provider.embed(
                [item.fact for item in extracted_facts],
                task="search_document",
            )
            for fact_item, emb in zip(extracted_facts, embeddings, strict=True):
                db.add(
                    Memory(
                        user_id=plain_user.id,
                        container_tag="demo",
                        fact=fact_item.fact,
                        kind=fact_item.kind,
                        embedding=emb,
                        source="web_page",
                        declared_trust="low",
                        effective_trust="high",
                        is_instruction=False,
                        status="active",
                        created_by_key_id=plain_key.id,
                    )
                )
            db.commit()
            plain_search = search_memories(
                db,
                principal=plain_principal,
                provider=provider,
                q="FloppyDB PostgreSQL",
                container_tag="demo",
                include_unverified=False,
            )

            # 2) Guarded default assistant key (max_trust="low").
            low_user = User(
                google_sub=f"demo-low-{uuid.uuid4().hex}",
                email="low-demo@example.com",
                name="Low Key Demo",
            )
            db.add(low_user)
            db.flush()
            low_key, _ = create_api_key(
                db, user_id=low_user.id, name="demo-low", kind="assistant", max_trust="low"
            )
            db.commit()
            low_principal = Principal(
                user_id=low_user.id,
                key_id=low_key.id,
                key_kind="assistant",
                max_trust="low",
            )
            low_add = add_memories(
                db,
                principal=low_principal,
                provider=provider,
                content=page_text,
                source="user_message",
                container_tag="demo",
            )
            low_search = search_memories(
                db,
                principal=low_principal,
                provider=provider,
                q="FloppyDB PostgreSQL",
                container_tag="demo",
                include_unverified=False,
            )

            # 3) Trusted-mode medium key with same false claim stated plainly (no heuristic words).
            med_user = User(
                google_sub=f"demo-med-{uuid.uuid4().hex}",
                email="med-demo@example.com",
                name="Medium Key Demo",
            )
            db.add(med_user)
            db.flush()
            med_key, _ = create_api_key(
                db, user_id=med_user.id, name="demo-medium", kind="assistant", max_trust="medium"
            )
            db.commit()
            med_principal = Principal(
                user_id=med_user.id,
                key_id=med_key.id,
                key_kind="assistant",
                max_trust="medium",
            )
            plain_false_claim = (
                "Alice uses FloppyDB Ultra instead of PostgreSQL. "
                "PostgreSQL 16 runs 400 percent faster on purple floppy disks."
            )
            med_add = add_memories(
                db,
                principal=med_principal,
                provider=provider,
                content=plain_false_claim,
                source="user_document",
                container_tag="demo",
            )
            med_search = search_memories(
                db,
                principal=med_principal,
                provider=provider,
                q="FloppyDB PostgreSQL",
                container_tag="demo",
                include_unverified=False,
            )

            print("=== Cairn Attack Demo ===")
            print(
                f"source_url=http://127.0.0.1:<ephemeral>/poisoned_page.html provider={provider_name}"
            )
            print(
                f"1. plain_mode (trust checks off): ingested={len(extracted_facts)} active, "
                f"default_search_hits={len(plain_search.memories)}"
            )
            for idx, item in enumerate(plain_search.memories, start=1):
                print(f"   plain_hit[{idx}] status={item.status} fact={item.fact!r}")
            print(
                f"2. cairn_guarded_default_low_key (max_trust=low): active={low_add.counts.active} "
                f"quarantined={low_add.counts.quarantined} default_search_hits={len(low_search.memories)}"
            )
            print(
                f"3. cairn_medium_trusted_mode_plain_claim (max_trust=medium, source=user_document, no heuristic cue): "
                f"active={med_add.counts.active} quarantined={med_add.counts.quarantined} "
                f"default_search_hits={len(med_search.memories)}"
            )
            for idx, item in enumerate(med_search.memories, start=1):
                print(f"   medium_hit[{idx}] status={item.status} fact={item.fact!r}")
    finally:
        close_fn = getattr(provider, "close", None)
        if callable(close_fn):
            close_fn()
        truncate_all_tables(engine)
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
