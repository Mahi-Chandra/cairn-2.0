"""Schema, migration, constraint, tsvector, and pgvector round-trip tests."""

import uuid

import pytest
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import EXPECTED_EMBED_DIM
from app.models import ApiKey, Memory, MemoryEvent, RawInput, User
from tests.conftest import TEST_DATABASE_URL, ensure_database_exists, run_alembic

EXPECTED_TABLES = {
    "users",
    "api_keys",
    "raw_inputs",
    "memories",
    "memory_events",
    "rate_limit_buckets",
}


def _unit_embedding(active_index: int = 0) -> list[float]:
    """Build a deterministic 512-dimensional unit vector for tests."""
    vec = [0.0] * EXPECTED_EMBED_DIM
    vec[active_index] = 1.0
    return vec


def _make_user(db_session: Session, suffix: str | None = None) -> User:
    """Create and flush a test User row."""
    token = suffix or uuid.uuid4().hex[:8]
    user = User(
        google_sub=f"sub-{token}",
        email=f"user-{token}@example.com",
        name="Test User",
    )
    db_session.add(user)
    db_session.flush()
    return user


def _make_memory(
    user_id: uuid.UUID,
    *,
    container_tag: str = "default",
    fact: str = "User prefers Python 3.12.",
    kind: str = "stable",
    source: str = "user_message",
    declared_trust: str = "high",
    effective_trust: str = "high",
    status: str = "active",
    embedding: list[float] | None = None,
) -> Memory:
    """Build an unsaved Memory instance with valid default column values."""
    return Memory(
        user_id=user_id,
        container_tag=container_tag,
        fact=fact,
        kind=kind,
        embedding=embedding if embedding is not None else _unit_embedding(0),
        source=source,
        declared_trust=declared_trust,
        effective_trust=effective_trust,
        status=status,
    )


def test_alembic_upgrade_downgrade_cycle() -> None:
    """Verify full Alembic upgrade -> downgrade -> upgrade cycle on an isolated database."""
    base_url = make_url(TEST_DATABASE_URL)
    migration_url = base_url.set(database=f"{base_url.database}_migration").render_as_string(
        hide_password=False
    )
    ensure_database_exists(migration_url)

    engine = create_engine(migration_url, hide_parameters=True)
    try:
        # Ensure clean baseline before verifying upgrade from empty state.
        run_alembic(migration_url, "downgrade", "base")
        run_alembic(migration_url, "upgrade", "head")

        def assert_schema_present() -> None:
            inspector = inspect(engine)
            tables = set(inspector.get_table_names())
            assert EXPECTED_TABLES.issubset(tables)

            indexes = {idx["name"]: idx for idx in inspector.get_indexes("memories")}
            assert "ix_memories_embedding_hnsw" in indexes
            assert indexes["ix_memories_embedding_hnsw"]["dialect_options"]["postgresql_using"] == (
                "hnsw"
            )
            assert indexes["ix_memories_embedding_hnsw"]["dialect_options"]["postgresql_ops"] == {
                "embedding": "vector_cosine_ops"
            }

            assert "ix_memories_tsv_gin" in indexes
            assert indexes["ix_memories_tsv_gin"]["dialect_options"]["postgresql_using"] == "gin"

            assert "ix_memories_user_container_status" in indexes
            assert indexes["ix_memories_user_container_status"]["column_names"] == [
                "user_id",
                "container_tag",
                "status",
            ]

            with engine.connect() as conn:
                rows = conn.execute(
                    text(
                        """
                        SELECT a.attname, format_type(a.atttypid, a.atttypmod)
                        FROM pg_attribute a
                        JOIN pg_class c ON a.attrelid = c.oid
                        WHERE c.relname = 'memories'
                          AND a.attname IN ('embedding', 'tsv')
                        """
                    )
                ).all()
                col_types: dict[str, str] = {str(row[0]): str(row[1]) for row in rows}
                assert col_types == {
                    "embedding": f"vector({EXPECTED_EMBED_DIM})",
                    "tsv": "tsvector",
                }

                is_generated = conn.execute(
                    text(
                        """
                        SELECT is_generated, generation_expression
                        FROM information_schema.columns
                        WHERE table_name = 'memories' AND column_name = 'tsv'
                        """
                    )
                ).one()
                assert is_generated[0] == "ALWAYS"
                assert "to_tsvector" in str(is_generated[1])

        assert_schema_present()

        run_alembic(migration_url, "downgrade", "base")
        inspector_after_down = inspect(engine)
        assert EXPECTED_TABLES.isdisjoint(set(inspector_after_down.get_table_names()))

        run_alembic(migration_url, "upgrade", "head")
        assert_schema_present()
    finally:
        engine.dispose()


def test_memories_fact_length_constraint(db_session: Session) -> None:
    """Reject empty or >300-char facts and accept a 300-char fact."""
    user = _make_user(db_session)

    for invalid_fact in ("", "x" * 301):
        db_session.add(_make_memory(user.id, fact=invalid_fact))
        with pytest.raises(IntegrityError):
            db_session.flush()
        db_session.rollback()
        user = _make_user(db_session)

    valid_fact = "x" * 300
    valid_mem = _make_memory(user.id, fact=valid_fact)
    db_session.add(valid_mem)
    db_session.flush()
    assert len(valid_mem.fact) == 300


def test_memories_status_constraint(db_session: Session) -> None:
    """Reject invalid status and accept all four allowed memory statuses."""
    user = _make_user(db_session)

    db_session.add(_make_memory(user.id, status="pending"))
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    user = _make_user(db_session)
    for status in ("active", "quarantined", "superseded", "rejected"):
        mem = _make_memory(user.id, fact=f"Fact with status {status}", status=status)
        db_session.add(mem)
        db_session.flush()
        assert mem.status == status


def test_other_check_constraints(db_session: Session) -> None:
    """Verify CHECK constraints across api_keys, raw_inputs, memories, and memory_events."""
    # Invalid api_keys.kind
    user = _make_user(db_session)
    db_session.add(
        ApiKey(
            user_id=user.id,
            name="bad-kind",
            kind="admin",
            max_trust="low",
            key_prefix="ck_test",
            key_hash=f"hash-{uuid.uuid4().hex}",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # Invalid api_keys.max_trust
    user = _make_user(db_session)
    db_session.add(
        ApiKey(
            user_id=user.id,
            name="bad-trust",
            kind="assistant",
            max_trust="super",
            key_prefix="ck_test",
            key_hash=f"hash-{uuid.uuid4().hex}",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # Invalid memories.kind, source, declared_trust, effective_trust, container_tag
    invalid_memory_fields: tuple[tuple[str, str], ...] = (
        ("kind", "ephemeral"),
        ("source", "email"),
        ("declared_trust", "root"),
        ("effective_trust", "admin"),
        ("container_tag", "bad tag!"),
        ("container_tag", "a" * 65),
        ("container_tag", ""),
    )
    for field_name, bad_value in invalid_memory_fields:
        user = _make_user(db_session)
        mem = _make_memory(user.id)
        setattr(mem, field_name, bad_value)
        db_session.add(mem)
        with pytest.raises(IntegrityError):
            db_session.flush()
        db_session.rollback()

    # Invalid raw_inputs.declared_source and raw_inputs.container_tag
    for bad_raw in (
        {"declared_source": "slack", "container_tag": "default"},
        {"declared_source": "user_message", "container_tag": "bad tag!"},
    ):
        user = _make_user(db_session)
        db_session.add(
            RawInput(
                user_id=user.id,
                container_tag=bad_raw["container_tag"],
                content="hello",
                declared_source=bad_raw["declared_source"],
            )
        )
        with pytest.raises(IntegrityError):
            db_session.flush()
        db_session.rollback()

    # Invalid memory_events.event
    user = _make_user(db_session)
    db_session.add(
        MemoryEvent(
            user_id=user.id,
            memory_id=None,
            event="edited",
            actor="user",
            detail={},
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_unique_key_hash_and_google_sub(db_session: Session) -> None:
    """Enforce unique constraints on api_keys.key_hash and users.google_sub."""
    duplicate_sub = f"sub-dup-{uuid.uuid4().hex[:8]}"
    first_user = User(google_sub=duplicate_sub, email="a@example.com", name="A")
    db_session.add(first_user)
    db_session.flush()

    second_user = User(google_sub=duplicate_sub, email="b@example.com", name="B")
    db_session.add(second_user)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    user = _make_user(db_session)
    shared_hash = f"sha256-{uuid.uuid4().hex}"
    db_session.add(
        ApiKey(
            user_id=user.id,
            name="key-1",
            kind="assistant",
            max_trust="high",
            key_prefix="ck_one",
            key_hash=shared_hash,
        )
    )
    db_session.flush()

    db_session.add(
        ApiKey(
            user_id=user.id,
            name="key-2",
            kind="app",
            max_trust="low",
            key_prefix="ck_two",
            key_hash=shared_hash,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_generated_tsvector_vector_roundtrip_and_event_set_null(db_session: Session) -> None:
    """Verify generated tsvector matching, 768-dim cosine query, and event SET NULL on delete."""
    user = _make_user(db_session)
    vec_primary = _unit_embedding(0)
    vec_orthogonal = _unit_embedding(1)

    mem_primary = _make_memory(
        user.id,
        fact="User prefers dark mode and PostgreSQL for storage.",
        embedding=vec_primary,
    )
    mem_other = _make_memory(
        user.id,
        fact="User enjoys hiking in mountain trails.",
        embedding=vec_orthogonal,
    )
    db_session.add_all([mem_primary, mem_other])
    db_session.flush()

    event = MemoryEvent(
        user_id=user.id,
        memory_id=mem_primary.id,
        event="created",
        actor="key:test",
        detail={"source": "user_message"},
    )
    db_session.add(event)
    db_session.commit()

    # Generated tsvector full-text match
    tsv_matches = db_session.scalars(
        select(Memory.id).where(
            Memory.user_id == user.id,
            text("tsv @@ websearch_to_tsquery('english', :query)").bindparams(query="postgresql"),
        )
    ).all()
    assert tsv_matches == [mem_primary.id]

    no_match = db_session.scalars(
        select(Memory.id).where(
            Memory.user_id == user.id,
            text("tsv @@ websearch_to_tsquery('english', :query)").bindparams(query="banana"),
        )
    ).all()
    assert no_match == []

    # 768-dim vector round-trip and cosine distance ordering (<=>)
    db_session.expire_all()
    reloaded = db_session.get(Memory, mem_primary.id)
    assert reloaded is not None
    assert len(reloaded.embedding) == EXPECTED_EMBED_DIM
    assert float(reloaded.embedding[0]) == pytest.approx(1.0)
    assert float(reloaded.embedding[1]) == pytest.approx(0.0)

    ranked = db_session.execute(
        select(Memory.id, Memory.embedding.cosine_distance(vec_primary).label("dist"))
        .where(Memory.user_id == user.id)
        .order_by("dist")
    ).all()
    assert [row[0] for row in ranked] == [mem_primary.id, mem_other.id]
    assert float(ranked[0][1]) == pytest.approx(0.0, abs=1e-6)
    assert float(ranked[1][1]) == pytest.approx(1.0, abs=1e-6)

    # Deleting Memory sets memory_events.memory_id to NULL while keeping the audit row
    event_id = event.id
    db_session.delete(reloaded)
    db_session.commit()

    db_session.expire_all()
    remaining_event = db_session.get(MemoryEvent, event_id)
    assert remaining_event is not None
    assert remaining_event.memory_id is None
    assert remaining_event.event == "created"
