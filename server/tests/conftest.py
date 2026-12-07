"""Shared pytest configuration and database fixtures."""

import os
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

os.environ.setdefault("SESSION_SECRET", "test-session-secret-at-least-32-chars-long")
os.environ.setdefault("LLM_PROVIDER", "fake")
os.environ.setdefault("ENABLE_INGEST_WORKER", "false")

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://cairn:cairn@localhost:5432/cairn_test",
)
os.environ.setdefault("DATABASE_URL", TEST_DATABASE_URL)

SERVER_DIR = Path(__file__).resolve().parents[1]
ALEMBIC_INI = SERVER_DIR / "alembic.ini"
MIGRATIONS_DIR = SERVER_DIR / "migrations"
_SAFE_DB_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")


def ensure_database_exists(db_url: str) -> None:
    """Create the target PostgreSQL database if it does not already exist."""
    parsed = make_url(db_url)
    db_name = parsed.database
    if not db_name or not _SAFE_DB_NAME_RE.match(db_name):
        raise ValueError(f"Unsafe or missing database name: {db_name!r}")

    maintenance_url = parsed.set(database="postgres")
    engine = create_engine(maintenance_url, isolation_level="AUTOCOMMIT", hide_parameters=True)
    try:
        with engine.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": db_name},
            ).scalar()
            if not exists:
                quoted = engine.dialect.identifier_preparer.quote_identifier(db_name)
                conn.execute(text(f"CREATE DATABASE {quoted}"))
    finally:
        engine.dispose()


def run_alembic(db_url: str, action: str, revision: str) -> None:
    """Run an Alembic upgrade or downgrade command against a specific database URL."""
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", db_url)
    prev_database_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = db_url
    try:
        if action == "upgrade":
            command.upgrade(cfg, revision)
        elif action == "downgrade":
            command.downgrade(cfg, revision)
        else:
            raise ValueError(f"Unsupported alembic action: {action!r}")
    finally:
        if prev_database_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev_database_url


def truncate_all_tables(engine: Engine) -> None:
    """Truncate all application tables in a verified test database."""
    db_name = engine.url.database or ""
    if not db_name.endswith(("_test", "_test_migration")):
        raise RuntimeError(
            f"Refusing to truncate non-test database {db_name!r}; "
            "database name must end with '_test' or '_test_migration'."
        )
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE users, api_keys, raw_inputs, memories, memory_events, rate_limit_buckets "
                "RESTART IDENTITY CASCADE"
            )
        )


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    """Ensure the test database exists, migrate to head, and yield a pooled engine."""
    from app.db import create_db_engine

    ensure_database_exists(TEST_DATABASE_URL)
    run_alembic(TEST_DATABASE_URL, "upgrade", "head")
    engine = create_db_engine(TEST_DATABASE_URL)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def db_session(db_engine: Engine) -> Iterator[Session]:
    """Yield an isolated SQLAlchemy session and clean all tables after each test."""
    truncate_all_tables(db_engine)
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
        truncate_all_tables(db_engine)
