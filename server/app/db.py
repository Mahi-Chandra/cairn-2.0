"""Sync SQLAlchemy engine, session factory, declarative base, and request dependency."""

from collections.abc import Iterator
from functools import lru_cache

import psycopg
from pgvector.psycopg import register_vector
from psycopg.types import TypeInfo
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import ConnectionPoolEntry

from app.config import get_settings

MIN_PGVECTOR_VERSION: tuple[int, int, int] = (0, 8, 0)


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""


def _register_pgvector_on_connect(
    dbapi_conn: DBAPIConnection,
    _connection_record: ConnectionPoolEntry,
) -> None:
    """Register pgvector adapters on psycopg connections once the vector extension exists."""
    if (
        isinstance(dbapi_conn, psycopg.Connection)
        and TypeInfo.fetch(dbapi_conn, "vector") is not None
    ):
        register_vector(dbapi_conn)


def create_db_engine(database_url: str | None = None) -> Engine:
    """Create a sync SQLAlchemy Engine with pre-ping and safe pgvector registration."""
    url = database_url if database_url is not None else get_settings().DATABASE_URL
    engine = create_engine(url, pool_pre_ping=True, hide_parameters=True)
    event.listen(engine, "connect", _register_pgvector_on_connect)
    return engine


def parse_pgvector_version(version_str: str) -> tuple[int, ...]:
    """Parse a Postgres pgvector extversion string like '0.8.7' into an integer tuple."""
    parts: list[int] = []
    for raw_part in version_str.strip().split("."):
        digits = ""
        for ch in raw_part:
            if ch.isdigit():
                digits += ch
            else:
                break
        if not digits:
            break
        parts.append(int(digits))
    if not parts:
        raise ValueError(f"Unparseable pgvector version string: {version_str!r}")
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def verify_pgvector_version(engine: Engine) -> str:
    """Verify PostgreSQL has the pgvector extension installed at >= 0.8.0."""
    with engine.connect() as conn:
        installed = conn.execute(
            text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        ).scalar_one_or_none()
    if installed is None:
        raise RuntimeError(
            "pgvector extension 'vector' is not installed in the database. "
            "PostgreSQL 16+ with pgvector >= 0.8.0 is required for hnsw.iterative_scan."
        )
    installed_str = str(installed)
    try:
        parsed = parse_pgvector_version(installed_str)
    except ValueError as exc:
        raise RuntimeError(
            f"Unrecognized pgvector version {installed_str!r}; pgvector >= 0.8.0 is required."
        ) from exc
    if parsed[:3] < MIN_PGVECTOR_VERSION:
        raise RuntimeError(
            f"Installed pgvector version {installed_str} is older than required 0.8.0 "
            "(needed for hnsw.iterative_scan). Upgrade pgvector to >= 0.8.0."
        )
    return installed_str


def verify_embedding_schema_dim(engine: Engine, expected_dim: int) -> None:
    """Verify the memories.embedding PostgreSQL column matches expected_dim when table exists."""
    with engine.connect() as conn:
        col_type = conn.execute(
            text(
                """
                SELECT format_type(a.atttypid, a.atttypmod)
                FROM pg_attribute a
                JOIN pg_class c ON a.attrelid = c.oid
                JOIN pg_namespace n ON c.relnamespace = n.oid
                WHERE n.nspname = current_schema()
                  AND c.relname = 'memories'
                  AND a.attname = 'embedding'
                  AND NOT a.attisdropped
                """
            )
        ).scalar_one_or_none()
    if col_type is None:
        return
    expected_type = f"vector({expected_dim})"
    if str(col_type) != expected_type:
        raise RuntimeError(
            f"Database column memories.embedding has type {col_type!r}, "
            f"expected {expected_type!r}. Run Alembic migrations before starting the server."
        )


@lru_cache
def get_engine() -> Engine:
    """Return the cached application SQLAlchemy Engine."""
    return create_db_engine()


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    """Return the cached sync sessionmaker bound to the application Engine."""
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def get_db() -> Iterator[Session]:
    """Yield one sync SQLAlchemy session per request, rolling back on error."""
    db = get_session_factory()()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
