"""Re-embed all Memory rows after migrating embedding vector dimension (e.g. 768 -> 512)."""

import sys

from sqlalchemy import select

from app.config import get_settings, validate_startup_settings
from app.db import get_session_factory
from app.models import Memory
from app.providers.factory import close_cached_provider, get_cached_provider

BATCH_SIZE = 50


def main() -> int:
    """Recompute embeddings for all existing Memory rows using the configured provider."""
    settings = get_settings()
    validate_startup_settings(settings)
    provider = get_cached_provider()
    db = get_session_factory()()
    updated = 0
    try:
        rows = list(db.execute(select(Memory).order_by(Memory.created_at.asc())).scalars().all())
        for start in range(0, len(rows), BATCH_SIZE):
            batch = rows[start : start + BATCH_SIZE]
            vectors = provider.embed([row.fact for row in batch], task="search_document")
            for row, vec in zip(batch, vectors, strict=True):
                row.embedding = vec
                updated += 1
            db.commit()
        print(f"Re-embedded {updated} memory row(s) at dim={settings.EMBED_DIM}.")
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
        close_cached_provider()


if __name__ == "__main__":
    sys.exit(main())
