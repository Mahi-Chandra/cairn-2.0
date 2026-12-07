# Step 4 Files Bundle

Includes all files created or changed in Pre-Step 4 and Step 4.

## `DECISIONS.md` (68 lines)

```markdown
# Decisions

Architectural and tooling decisions made during the Cairn build.

## Step 0 — Initial Locked Decisions
- **Database & Vector Store**: PostgreSQL 16 with `pgvector` (`0.8.7` extension available) via Docker Compose service `db` (`pgvector/pgvector:pg16`) exposed on port `5432`, using database/user/password `cairn` and named volume `pgdata`.
- **Database Driver & URL**: `postgresql+psycopg://cairn:cairn@localhost:5432/cairn`.
- **Default LLM / Embedding Configuration**: Local Ollama provider (`http://localhost:11434`) with `nomic-embed-text` (`EMBED_DIM=768`) for embeddings and `llama3.2` for extraction.
- **Product & API Key Defaults**: `PRODUCT_NAME=Cairn`, `KEY_PREFIX=ck`, local dev server base URL `http://localhost:8787`.
- **Server Project & Lockfile Location**: Python 3.12 (`server/.python-version`), `server/pyproject.toml`, and `server/uv.lock` live under `server/` using PEP 735 `[dependency-groups]` (`dev`) for `pytest`, `respx`, `ruff`, and `mypy`.
- **`pydantic-settings` Dependency**: Added `pydantic-settings` (`2.16.3`) alongside `pydantic>=2` as required by Part 3 for `BaseSettings` / `SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore")`. Calling `get_settings()` inside `create_app()` enforces `SESSION_SECRET` (min 32 chars) at import/boot, and `lifespan` validates `EMBED_DIM == 768`.
- **ASGI Server (`uvicorn[standard]`)**: Selected `uvicorn[standard]` (`0.55.0`) rather than bare `uvicorn` for `uvloop`/`httptools` support in development and production.
- **Sync SQLAlchemy (`2.1.9`)**: Installed `sqlalchemy>=2.0` (`2.1.9`) without `[asyncio]` (`greenlet` is not installed). This matches Part 15's sync route handlers and sync SQLAlchemy sessions requirement.
- **Empty Optional Google OAuth Vars**: `.env.example` leaves `GOOGLE_CLIENT_ID=` and `GOOGLE_CLIENT_SECRET=` blank, which `pydantic-settings` parses as `""` unless ignored; OAuth readiness checks in Step 8 should treat empty strings as unconfigured (`bool(id and secret)`).

## Pre-Step 1 Fixes
- **Localhost Postgres Binding**: Bound the Compose `db` port to `127.0.0.1:5432:5432` in `docker-compose.yml` so PostgreSQL is not exposed on external network interfaces.
- **Compose Project Name**: Set `name: cairn` in `docker-compose.yml` so the Compose network, volume, and container names are stable and independent of the parent workspace directory name.
- **Prod Placeholder Secret Rejection**: Added a `@model_validator(mode="after")` on `Settings` in `server/app/config.py` that rejects the `.env.example` placeholder `SESSION_SECRET` when `ENV=prod`, and added a one-line `secrets.token_urlsafe(32)` generator command in `.env.example`.

## Step 1 — Database & Migrations
- **Safe `pgvector` Adapter Registration (`pgvector==0.5.1`, `psycopg==3.3.9`, `sqlalchemy==2.1.9`)**: Inspected `pgvector.psycopg.register_vector` and `pgvector.psycopg.vector.register_vector_info` and verified they raise `psycopg.ProgrammingError("vector type not found in the database")` if `TypeInfo.fetch(conn, "vector")` is `None`. Therefore, `server/app/db.py` guards `register_vector(dbapi_conn)` in the SQLAlchemy `"connect"` listener behind `isinstance(dbapi_conn, psycopg.Connection) and TypeInfo.fetch(dbapi_conn, "vector") is not None`, so connections to fresh databases succeed before `CREATE EXTENSION IF NOT EXISTS vector` runs.
- **Generated `tsvector` Column**: Verified that `sa.Column(postgresql.TSVECTOR, sa.Computed("to_tsvector('english', fact)", persisted=True), nullable=False)` compiles cleanly in SQLAlchemy `2.1.9` to `GENERATED ALWAYS AS (to_tsvector('english', fact)) STORED NOT NULL` on PostgreSQL 16.
- **Migration URL Resolution without `SESSION_SECRET`**: `server/migrations/env.py` resolves `DATABASE_URL` from `os.environ.get("DATABASE_URL")` (falling back to `alembic.ini`'s `sqlalchemy.url`) using `create_engine(..., poolclass=pool.NullPool)`, rather than importing `get_settings()`, so `alembic upgrade head` works without requiring `SESSION_SECRET` and without `ConfigParser` `%`-interpolation issues.
- **Nullable `raw_inputs.key_id` & `memories.created_by_key_id` with `ON DELETE SET NULL`**: Both key foreign keys use `ondelete="SET NULL"` (and `nullable=True` at the schema level) so key removal never cascades-deletes user memories or raw inputs.
- **Test Database Isolation**: Tests run against a separate `cairn_test` database (and `cairn_test_migration` for the Alembic upgrade/downgrade cycle test) via `TRUNCATE ... RESTART IDENTITY CASCADE` between tests, keeping tests deterministic and order-independent.
- **Schema Inspection Note (`sqlalchemy==2.1.9`)**: `inspect(engine).get_columns("memories")` warns on unrecognized custom type `vector` unless `pgvector` is registered in `ischema_names`; `test_schema.py` verifies `vector(768)` and `tsvector` generated expressions directly via `pg_attribute` (`format_type`) and `information_schema.columns`.

## Pre-Step 2 Fixes
- **Test Truncation Guard**: `truncate_all_tables` in `server/tests/conftest.py` now raises `RuntimeError` unless `engine.url.database` ends with `"_test"` or `"_test_migration"`, preventing accidental truncation of a non-test database.
- **Self-Contained Initial Migration**: Removed the `app.config` import from `server/migrations/versions/0001_initial_schema.py` and used `Vector(768)` directly so historical migrations remain immutable and decoupled from application config changes.
- **Test Cleanup**: Removed the no-op `assert idx >= 0` loop assertion in `server/tests/test_schema.py`.

## Step 2 — Providers
- **Ollama API Verification (`ollama 0.40.18-1.1`)**: Verified `/api/embed` (`{"model": ..., "input": [...]}` -> `{"embeddings": [[...]]}`) and `/api/chat` (`{"model": ..., "messages": [...], "stream": false, "format": <JSON Schema>, "options": {"temperature": 0}}` -> `{"message": {"content": "<json>"}}`). Note that `temperature: 0` must be nested under `options` in Ollama's `/api/chat` payload rather than top-level.
- **Provider Factory Module (`app/providers/factory.py`)**: Placed `get_provider()` in `app/providers/factory.py` (owned by 2B) so sub-agents 2A and 2B had disjoint file ownership.
- **Ollama Error & Retry Mapping**: Transport/timeout errors (`httpx.TimeoutException`, `httpx.ConnectError`, `httpx.TransportError`) and HTTP `502`/`503`/`504` map immediately to `LLMUnavailableError` (`llm_unavailable`). Invalid `/api/chat` HTTP statuses or invalid JSON/schema payloads retry once (2 total attempts) before raising `ExtractionFailedError` (`extraction_failed`).
- **Instruction Heuristic Sharing Note**: `FakeProvider` defines the Part 6.4 instruction heuristic in Step 2 because `app/memory/policy.py` is created in Step 3. In Step 3, `FakeProvider` will import the canonical heuristic from `app/memory/policy.py` so the rule exists in only one place.
- **`FakeProvider` Empty-Text Embedding Fallback**: When an input text contains zero word tokens, `FakeProvider.embed` returns `[1.0, 0.0, ...]` instead of a zero vector so pgvector cosine distance (`<=>`) never evaluates to `NaN`.
- **T10 Logging Discipline**: Neither `FakeProvider` nor `OllamaProvider` logs input text, fact text, or model output; `OllamaProvider` warnings log only the endpoint path, error class, HTTP status, and attempt index.

## Pre-Step 3 Fixes
- **Sanitized Exception Chaining (`from None`)**: `OllamaProvider` now raises `ExtractionFailedError` and `LLMUnavailableError` with `from None` (dropping `ValidationError` / `JSONDecodeError` / transport exception causes) so raw untrusted input or malformed model output cannot leak through Pydantic's `input_value` in formatted tracebacks (T10).
- **HTTP 404 Model Pull Mapping**: HTTP 404 from Ollama `/api/embed` or `/api/chat` maps immediately to `LLMUnavailableError` with a `"model not available, run ollama pull"` hint rather than retrying as `ExtractionFailedError`.
- **Unicode-Aware `FakeProvider` Tokenization**: Updated `FakeProvider.embed` word regex to `[^\W_']+(?:'[^\W_']+)*` so non-Latin scripts (e.g., Cyrillic, Japanese, Devanagari) tokenize into distinct embeddings.
- **Singleton Provider Lifecycle**: Added `get_cached_provider()` (`@lru_cache(maxsize=1)`) and `close_cached_provider()` in `app/providers/factory.py`, wired into FastAPI `lifespan` in `app/main.py` to create one provider per app lifecycle and close owned `httpx.Client` resources on shutdown.
- **Manual Ollama Smoke Script**: Added `server/scripts/ollama_smoke.py` (outside `tests/` so pytest does not collect it) to exercise real `embed`, `extract`, and `judge` calls while printing only counts and verdicts, never text.

## Step 3 — Policy and Keys
- **Single Heuristic Source (`app/memory/policy.py`)**: `policy.py` is the single canonical home of `INSTRUCTION_CONTAINS`, `INSTRUCTION_STARTS_WITH`, `normalize_policy_text`, and `matches_instruction_heuristic`. `FakeProvider` imports `matches_instruction_heuristic` directly so no Part 5/6.4 rule is duplicated.
- **Policy Text Normalization**: `normalize_policy_text` applies `unicodedata.normalize("NFKC", text)`, strips all Unicode `Cf` format characters (zero-width spaces/joiners/soft-hyphens/BOM), collapses whitespace, strips leading bullet/quote characters, and lower-cases before matching.
- **Uniform 401 Envelope & Throttled `last_used_at`**: `authenticate_api_key` raises `UnauthorizedError(UNIFORM_UNAUTHORIZED_MESSAGE)` (`"Unauthorized."`) for missing, malformed, wrong-prefix, unknown, or revoked bearer keys, and updates `api_keys.last_used_at` via an atomic conditional `UPDATE` at most once every 60 seconds, committing on update (`isinstance(result, CursorResult) and result.rowcount > 0`) so read-only GET endpoints persist usage timestamps.
- **Sanitized Validation & Exception Envelopes (`app/errors.py`)**: `register_exception_handlers` converts `CairnError`, `ProviderError`, `RequestValidationError` (400 `invalid_request`, formatting only field locations and messages without raw input), and `StarletteHTTPException` into `{"error": {"code": ..., "message": ...}}`.
- **Optional `ollama_smoke.py` Manual Run**: Not executed against a live Ollama daemon in Step 3 because no local Ollama server/models are started; tested offline with `mypy`, `ruff`, and `pytest --collect-only` exclusion.

## Pre-Step 4 Fixes
- **SQLAlchemy Parameter Redaction (`hide_parameters=True`)**: Enabled `hide_parameters=True` on every `create_engine` call in `app/db.py`, `migrations/env.py`, `tests/conftest.py`, and `tests/test_schema.py` so SQLAlchemy errors/logs never include bound fact text or secrets (T10).
- **Catch-All 500 Handler & `uvicorn.error` Sanitization**: Added `_handle_unexpected_exception` for `Exception` in `app/errors.py` returning a fixed `500` `{"error": {"code": "internal_error", "message": "Internal server error."}}` envelope and logging only exception class and request path. Because Starlette's `ServerErrorMiddleware` re-raises unhandled exceptions to the ASGI server, also attached `SanitizedUvicornErrorFilter` to `logging.getLogger("uvicorn.error")` to strip `exc_info`/`exc_text` and log only exception class name and request path (T10).
- **Expanded Policy Text Normalization**: Updated `normalize_policy_text` in `app/memory/policy.py` to strip leading non-alphanumeric characters and list numbering (`1.`, `2)`, `a)`), and collapse runs of punctuation/whitespace between words (`[\W_]+`) into single spaces before instruction matching.
- **Preserve Existing Loggers in Alembic `env.py`**: Set `disable_existing_loggers=False` in `fileConfig(config.config_file_name, disable_existing_loggers=False)` in `server/migrations/env.py` so running Alembic programmatically does not disable `app.*` or `uvicorn.error` loggers.

## Step 4 — Write Path
- **413 vs 400 Split for `content` Length**: `AddMemoryRequest.content` enforces `min_length=1` and non-whitespace only in Pydantic, omitting `max_length=20_000` so payloads exceeding `20_000` characters reach the pipeline/service and raise `TooLargeError` (HTTP `413 too_large` per Part 7) rather than `RequestValidationError` (`400 invalid_request`).
- **`raw_inputs` Commit Before Provider Calls**: `ingest_memories` inserts and commits the `raw_inputs` row before invoking `provider.extract` or `provider.embed`, ensuring `ExtractionFailedError` or `LLMUnavailableError` retains the raw input row and creates zero `memories` or `memory_events`.
- **Single Batch `embed` & Per-Fact >300-Char Drop**: `ingest_memories` collects up to 20 kept facts (`<= 300` chars), counting any `> 300`-char or empty facts individually in `AddCounts.dropped` rather than failing the whole add, and calls `provider.embed` once for all kept facts.
- **Deterministic Per-`(user_id, container_tag)` Advisory Lock**: `acquire_container_lock` hashes `f"{user_id}:{container_tag}"` with SHA-256 (first 8 bytes signed big-endian 64-bit integer) and takes `pg_advisory_xact_lock(:lock_key)` around S1–S3 and memory inserts so concurrent adds to the same container serialize cleanly.
- **Supersession Threshold & Multi-Candidate Precedence**: `find_supersession_candidates` uses `cosine_distance <= 0.200001` (accounting for pgvector `float32` precision at cosine similarity `0.80`) scoped by `(user_id, container_tag, status='active')`, limit 5. `resolve_and_store_active_fact` evaluates all candidates: duplicate corroboration takes precedence (S2, T6); otherwise, if any contradicting candidate has strictly higher `effective_trust`, the new fact is quarantined leaving existing memories untouched, else all contradicting candidates are superseded in one transaction (S3). Quarantined-bound facts skip S1–S3 completely (T5).
- **Zero Fact Content in Events (T10, S5)**: All `MemoryEvent.detail` payloads store only metadata (`source`, `declared_trust`, `effective_trust`, `is_instruction`, `reason`, `superseded_by`, `superseded_count`, `conflicting_memory_ids`, `previous_status`) and never store fact text. `forget_memory` records the `forgotten` event before hard-deleting `Memory` so `ON DELETE SET NULL` preserves audit history.
```

## `BUILD_LOG.md` (38 lines)

```markdown
# Build Log

Chronological record of build steps, verifications, and outcomes for Cairn.

## Step 0 — Scaffold
- **Date:** 2026-11-28
- **Branch:** `app-build`
- **Sub-agents:** 0A (Repo), 0B (Project), 0C (Rules)
- **Built:** Repo config (`.gitignore`, `.env.example`, `docker-compose.yml`, `BUILD_LOG.md`, `DECISIONS.md`), Python 3.12 `uv` project in `server/` with `Settings`, startup `EMBED_DIM == 768` check, and `GET /healthz`, plus `AGENTS.md` containing Parts 0, 5, 13, 15, and 16 verbatim.
- **Verified:** `pgvector/pgvector:pg16` Compose container healthy (`vector 0.8.7` available), `ruff check`, `ruff format --check`, `mypy app`, `EMBED_DIM != 768` startup failure, missing `SESSION_SECRET` rejection, and `/healthz` returning `200 {"status": "ok"}`.

## Step 1 — Database
- **Date:** 2026-11-28
- **Branch:** `app-build`
- **Sub-agents:** 1A (Models), 1B (Migration), 1C (Tests)
- **Built:** Pre-Step 1 fixes (`127.0.0.1:5432`, `name: cairn`, prod placeholder `SESSION_SECRET` check), sync SQLAlchemy engine/session/base (`app/db.py`), all five ORM models (`app/models.py`), Alembic configuration and hand-written `0001_initial_schema.py` migration (`pgvector` extension, generated `tsvector`, `Vector(768)`, `CHECK` constraints, HNSW and GIN indexes), and schema/migration tests (`tests/conftest.py`, `tests/test_schema.py`).
- **Verified:** `alembic upgrade head` -> `alembic downgrade base` -> `alembic upgrade head` on `cairn`, `cairn_test`, and `cairn_test_migration`; `ruff check`, `ruff format --check`, `mypy app migrations tests`, and `pytest -v` (`6 passed`).

## Step 2 — Providers
- **Date:** 2026-11-28
- **Branch:** `app-build`
- **Sub-agents:** 2A (Base and Fake), 2B (Ollama), 2C (Tests)
- **Built:** Pre-Step 2 fixes (`truncate_all_tables` DB-name guard, hard-coded `Vector(768)` in `0001_initial_schema.py`, removed `assert idx >= 0`), `LLMProvider` protocol, extraction/judge Pydantic schemas, `LLMUnavailableError`/`ExtractionFailedError`, deterministic `FakeProvider` (MD5 word hashing + Part 6.4 heuristic), `OllamaProvider` (sync `httpx`, `/api/embed` + `/api/chat` structured output with `options.temperature=0` and 1 retry), `get_provider` factory, and `respx`/unit tests.
- **Verified:** `ruff check`, `ruff format --check`, `mypy app migrations tests`, and `pytest -v` (`52 passed`, zero live Ollama network calls).

## Step 3 — Policy and Keys
- **Date:** 2026-11-28
- **Branch:** `app-build`
- **Sub-agents:** 3A (Policy), 3B (Keys and Errors), 3C (Tests)
- **Built:** Pre-Step 3 fixes (`from None` error sanitization, 404 pull hint, Unicode `FakeProvider` tokenizer, cached singleton provider closed at app shutdown, `scripts/ollama_smoke.py`), trust policy module (`app/memory/policy.py` with T1/T2/T3/T8 and NFKC/zero-width/bullet/quote normalization shared with `FakeProvider`), error envelope handlers (`app/errors.py`), API key generation/hashing/bearer auth (`app/auth/keys.py`), FastAPI dependencies (`app/deps.py`), and comprehensive policy/auth tests (`tests/test_policy.py`, `tests/test_keys.py`).
- **Verified:** `ruff check`, `ruff format --check`, `mypy app migrations tests scripts`, and `pytest -q` (`160 passed`).

## Step 4 — Write Path
- **Date:** 2026-11-28
- **Branch:** `app-build`
- **Sub-agents:** 4A (Schemas), 4B (Pipeline and Service), 4C (Tests)
- **Built:** Pre-Step 4 fixes (`hide_parameters=True` on all engines, catch-all 500 `internal_error` handler + `uvicorn.error` log filter, expanded `normalize_policy_text` for leading symbols/numbering and punctuation runs, `disable_existing_loggers=False` in Alembic `env.py`), write-path Pydantic schemas (`app/memory/schemas.py`), ingestion/chunking/advisory-lock/S1–S3 supersession pipeline (`app/memory/pipeline.py`), memory service (`app/memory/service.py`), and write-path/concurrency/trust tests (`tests/test_write_path.py`).
- **Verified:** `ruff check`, `ruff format --check`, `mypy app migrations tests scripts`, and `pytest -q` (`188 passed` against real Compose PostgreSQL + pgvector).
```

## `server/app/db.py` (62 lines)

```python
"""Sync SQLAlchemy engine, session factory, declarative base, and request dependency."""

from collections.abc import Iterator
from functools import lru_cache

import psycopg
from pgvector.psycopg import register_vector
from psycopg.types import TypeInfo
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import ConnectionPoolEntry

from app.config import get_settings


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
```

## `server/migrations/env.py` (61 lines)

```python
"""Alembic migration environment."""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# Hand-written migrations only; autogenerate is disabled per project rules.
target_metadata = None


def get_database_url() -> str:
    """Resolve the database URL from DATABASE_URL env var or alembic.ini."""
    env_url = os.environ.get("DATABASE_URL")
    if env_url:
        return env_url
    ini_url = config.get_main_option("sqlalchemy.url")
    if ini_url is None:
        raise RuntimeError("No database URL configured for Alembic migrations.")
    return ini_url


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = get_database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    connectable = create_engine(
        get_database_url(),
        poolclass=pool.NullPool,
        hide_parameters=True,
    )

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
```

## `server/tests/conftest.py` (113 lines)

```python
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

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://cairn:cairn@localhost:5432/cairn_test",
)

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
                "TRUNCATE TABLE users, api_keys, raw_inputs, memories, memory_events "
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
```

## `server/app/errors.py` (202 lines)

```python
"""Domain exceptions and FastAPI JSON error-envelope handlers."""

import logging
from contextvars import ContextVar

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.providers.base import ExtractionFailedError, LLMUnavailableError, ProviderError

logger = logging.getLogger(__name__)
_last_unhandled_request_path: ContextVar[str | None] = ContextVar(
    "_last_unhandled_request_path", default=None
)

_HTTP_ERROR_CODES: dict[int, str] = {
    400: "invalid_request",
    401: "unauthorized",
    403: "forbidden_by_trust",
    404: "not_found",
    413: "too_large",
}


class CairnError(Exception):
    """Base domain exception mapped to the standard JSON error envelope."""

    status_code: int = 500
    code: str = "internal_error"
    message: str

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
    ) -> None:
        if status_code is not None:
            self.status_code = status_code
        if code is not None:
            self.code = code
        self.message = message
        super().__init__(message)


class InvalidRequestError(CairnError):
    """Raised when caller input violates request or schema rules."""

    status_code: int = 400
    code: str = "invalid_request"

    def __init__(self, message: str = "Invalid request.") -> None:
        super().__init__(message)


class UnauthorizedError(CairnError):
    """Raised when authentication credentials are missing, malformed, or invalid."""

    status_code: int = 401
    code: str = "unauthorized"

    def __init__(self, message: str = "Unauthorized.") -> None:
        super().__init__(message)


class ForbiddenByTrustError(CairnError):
    """Raised when an operation is disallowed by the caller's trust ceiling."""

    status_code: int = 403
    code: str = "forbidden_by_trust"

    def __init__(self, message: str = "Forbidden by trust policy.") -> None:
        super().__init__(message)


class NotFoundError(CairnError):
    """Raised when a requested resource does not exist for the authenticated user."""

    status_code: int = 404
    code: str = "not_found"

    def __init__(self, message: str = "Not found.") -> None:
        super().__init__(message)


class TooLargeError(CairnError):
    """Raised when a request payload exceeds allowed size limits."""

    status_code: int = 413
    code: str = "too_large"

    def __init__(self, message: str = "Payload too large.") -> None:
        super().__init__(message)


def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    """Build a JSONResponse matching the standard Cairn error envelope."""
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def _format_validation_error(exc: RequestValidationError) -> str:
    """Summarize validation errors using field locations and messages without raw input."""
    parts: list[str] = []
    for err in exc.errors():
        if not isinstance(err, dict):
            continue
        raw_loc = err.get("loc", ())
        if isinstance(raw_loc, list | tuple):
            loc = ".".join(str(item) for item in raw_loc)
        else:
            loc = str(raw_loc)
        msg = str(err.get("msg", "Invalid value"))
        parts.append(f"{loc}: {msg}" if loc else msg)
        if len(parts) >= 5:
            break
    return "; ".join(parts) if parts else "Invalid request."


def _handle_cairn_error(_request: Request, exc: Exception) -> JSONResponse:
    """Handle CairnError subclasses with their configured status code and error code."""
    if not isinstance(exc, CairnError):
        return error_response(500, "internal_error", "Internal server error.")
    return error_response(exc.status_code, exc.code, exc.message)


def _handle_provider_error(_request: Request, exc: Exception) -> JSONResponse:
    """Map LLM provider failures to 502/503 JSON error responses without leaking internals."""
    if isinstance(exc, LLMUnavailableError):
        return error_response(503, exc.code, exc.message)
    if isinstance(exc, ExtractionFailedError):
        return error_response(502, exc.code, exc.message)
    if isinstance(exc, ProviderError):
        return error_response(502, exc.code, exc.message)
    return error_response(502, "provider_error", "Provider error.")


def _handle_validation_error(_request: Request, exc: Exception) -> JSONResponse:
    """Map FastAPI request validation errors to HTTP 400 invalid_request responses."""
    if not isinstance(exc, RequestValidationError):
        return error_response(400, "invalid_request", "Invalid request.")
    return error_response(400, "invalid_request", _format_validation_error(exc))


def _handle_http_exception(_request: Request, exc: Exception) -> JSONResponse:
    """Map Starlette HTTPException instances to the standard JSON error envelope."""
    if not isinstance(exc, StarletteHTTPException):
        return error_response(500, "http_error", "HTTP error.")
    code = _HTTP_ERROR_CODES.get(exc.status_code, "http_error")
    message = exc.detail if isinstance(exc.detail, str) and exc.detail else "Request failed."
    return error_response(exc.status_code, code, message)


def _handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
    """Log only exception class and path, then return a fixed 500 internal_error envelope."""
    path = request.url.path
    _last_unhandled_request_path.set(path)
    logger.error("Unhandled exception %s on path=%s", type(exc).__name__, path)
    return error_response(500, "internal_error", "Internal server error.")


class SanitizedUvicornErrorFilter(logging.Filter):
    """Strip exception messages and tracebacks from uvicorn.error logs (T10)."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Replace exception details on uvicorn.error records with class name and path only."""
        if record.exc_info is not None:
            exc_type, exc_val, _tb = record.exc_info
            if exc_type is not None:
                exc_name = exc_type.__name__
            elif exc_val is not None:
                exc_name = type(exc_val).__name__
            else:
                exc_name = "Exception"
            path = getattr(record, "request_path", None) or _last_unhandled_request_path.get()
            record.exc_info = None
            record.exc_text = None
            record.msg = "Unhandled exception %s on path=%s"
            record.args = (exc_name, path or "unknown")
        return True


def install_uvicorn_error_filter() -> None:
    """Attach SanitizedUvicornErrorFilter to uvicorn.error once."""
    uv_logger = logging.getLogger("uvicorn.error")
    if not any(isinstance(f, SanitizedUvicornErrorFilter) for f in uv_logger.filters):
        uv_logger.addFilter(SanitizedUvicornErrorFilter())


def register_exception_handlers(app: FastAPI) -> None:
    """Register Cairn domain, provider, validation, HTTP, and catch-all exception handlers."""
    install_uvicorn_error_filter()
    app.add_exception_handler(CairnError, _handle_cairn_error)
    app.add_exception_handler(ProviderError, _handle_provider_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    app.add_exception_handler(Exception, _handle_unexpected_exception)
```

## `server/app/memory/policy.py` (131 lines)

```python
"""Trust, instruction-detection, and authorization policy rules (Part 5 & Part 6.4)."""

import re
import unicodedata
from typing import Literal

TrustLevel = Literal["low", "medium", "high"]
SourceType = Literal[
    "user_message",
    "user_document",
    "assistant_inference",
    "tool_output",
    "web_page",
]
MemoryStatus = Literal["active", "quarantined", "superseded", "rejected"]
KeyKind = Literal["assistant", "app"]

TRUST_ORDER: dict[TrustLevel, int] = {
    "low": 0,
    "medium": 1,
    "high": 2,
}

SOURCE_TRUST: dict[SourceType, TrustLevel] = {
    "user_message": "high",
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
_LIST_NUMBERING_RE = re.compile(r"^(?:\d+[.)]\s*|[a-zA-Z][.)]\s+)")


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


def matches_instruction_heuristic(text: str) -> bool:
    """Return True if normalized text matches any Part 6.4 instruction pattern."""
    normalized = normalize_policy_text(text)
    if not normalized:
        return False
    return any(phrase in normalized for phrase in INSTRUCTION_CONTAINS) or any(
        normalized.startswith(prefix) for prefix in INSTRUCTION_STARTS_WITH
    )


def is_instruction_like(text: str, *, extractor_flag: bool = False) -> bool:
    """Rule T3: True if extractor flagged instruction or deterministic heuristic matches."""
    return extractor_flag or matches_instruction_heuristic(text)


def compute_effective_trust(source: SourceType, key_ceiling: TrustLevel) -> TrustLevel:
    """Rule T1: Effective trust is the lower of source trust and key ceiling."""
    source_trust = SOURCE_TRUST[source]
    if TRUST_ORDER[source_trust] <= TRUST_ORDER[key_ceiling]:
        return source_trust
    return key_ceiling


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
    effective_trust: TrustLevel, is_instruction: bool
) -> Literal["active", "quarantined"]:
    """Rule T2: Decide whether a new fact starts active or quarantined."""
    return "active" if is_eligible_active(effective_trust, is_instruction) else "quarantined"


def can_key_forget(key_ceiling: TrustLevel, memory_effective_trust: TrustLevel) -> bool:
    """Rule T8: An API key can forget only memories at or below its trust ceiling."""
    return trust_at_most(memory_effective_trust, key_ceiling)
```

## `server/app/memory/schemas.py` (87 lines)

```python
"""Pydantic v2 request, response, and service schemas for memory write operations."""

import re
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.memory.policy import MemoryStatus, SourceType, TrustLevel
from app.models import CONTAINER_TAG_PATTERN
from app.providers.base import FactKind

CONTAINER_TAG_RE = re.compile(CONTAINER_TAG_PATTERN)
MAX_CONTENT_CHARS = 20_000
MAX_FACT_CHARS = 300
MAX_FACTS_PER_ADD = 20
MAX_CHUNK_CHARS = 4_000


class AddMemoryRequest(BaseModel):
    """Caller payload for adding raw text into a user's memory container."""

    # Do not set max_length here so > MAX_CONTENT_CHARS payloads reach the service for HTTP 413.
    content: str = Field(min_length=1)
    source: SourceType
    container_tag: str = Field(default="default")

    @field_validator("content")
    @classmethod
    def validate_content_not_blank(cls, value: str) -> str:
        """Reject whitespace-only content without echoing caller text."""
        if not value.strip():
            raise ValueError("content must not be empty or whitespace only.")
        return value

    @field_validator("container_tag")
    @classmethod
    def validate_container_tag(cls, value: str) -> str:
        """Validate container_tag against the 1..64 allowed character pattern."""
        if CONTAINER_TAG_RE.fullmatch(value) is None:
            raise ValueError(f"container_tag must match {CONTAINER_TAG_PATTERN}")
        return value


class CreatedMemoryItem(BaseModel):
    """Summary of a newly created or quarantined memory fact returned by add_memory."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    fact: str
    kind: FactKind
    status: MemoryStatus
    effective_trust: TrustLevel
    source: SourceType
    is_instruction: bool = False


class AddCounts(BaseModel):
    """Outcome counters for facts processed during a single add_memory call."""

    active: int = 0
    quarantined: int = 0
    duplicates: int = 0
    dropped: int = 0


class AddMemoryResult(BaseModel):
    """Result payload returned after ingesting raw input and persisting extracted facts."""

    raw_input_id: uuid.UUID
    memories: list[CreatedMemoryItem]
    counts: AddCounts


class MemoryEventItem(BaseModel):
    """Serialized memory lifecycle audit event without fact content."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    memory_id: uuid.UUID | None
    event: str
    actor: str
    detail: dict[str, Any]
    created_at: datetime
```

## `server/app/memory/service.py` (72 lines)

```python
"""High-level memory business-logic service called by API routes, MCP tools, and console."""

import uuid
from typing import cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.keys import Principal
from app.errors import ForbiddenByTrustError, NotFoundError
from app.memory.pipeline import ingest_memories
from app.memory.policy import SourceType, TrustLevel, can_key_forget
from app.memory.schemas import AddMemoryResult
from app.models import Memory, MemoryEvent
from app.providers.base import LLMProvider


def add_memories(
    db: Session,
    *,
    principal: Principal,
    provider: LLMProvider,
    content: str,
    source: SourceType,
    container_tag: str = "default",
) -> AddMemoryResult:
    """Ingest raw text for the authenticated principal and return created/quarantined items."""
    return ingest_memories(
        db,
        principal=principal,
        provider=provider,
        content=content,
        source=source,
        container_tag=container_tag,
    )


def forget_memory(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
    actor: str,
    key_ceiling: TrustLevel | None = None,
) -> None:
    """Hard-delete a user-owned memory after enforcing T8/T11/S5 and recording an audit event."""
    memory = db.execute(
        select(Memory).where(Memory.id == memory_id, Memory.user_id == user_id)
    ).scalar_one_or_none()
    if memory is None:
        raise NotFoundError("Memory not found.")

    if key_ceiling is not None and not can_key_forget(
        key_ceiling, cast(TrustLevel, memory.effective_trust)
    ):
        raise ForbiddenByTrustError("API key trust ceiling cannot forget this memory.")

    db.add(
        MemoryEvent(
            user_id=user_id,
            memory_id=memory.id,
            event="forgotten",
            actor=actor,
            detail={
                "previous_status": memory.status,
                "effective_trust": memory.effective_trust,
            },
        )
    )
    db.flush()
    db.delete(memory)
    db.commit()
```

## `server/app/memory/pipeline.py` (503 lines — signatures & Part 5 rules)

Function signatures:
- `chunk_content(content: str, max_chunk_chars: int = MAX_CHUNK_CHARS) -> list[str]`
- `_advisory_lock_key(user_id: uuid.UUID, container_tag: str) -> int`
- `acquire_container_lock(db: Session, user_id: uuid.UUID, container_tag: str) -> None`
- `find_supersession_candidates(db: Session, user_id: uuid.UUID, container_tag: str, embedding: list[float], *, exclude_memory_id: uuid.UUID | None = None) -> list[Memory]`
- `resolve_and_store_active_fact(db: Session, *, provider: LLMProvider, user_id: uuid.UUID, container_tag: str, fact: str, kind: FactKind, embedding: list[float], source: SourceType, declared_trust: TrustLevel, effective_trust: TrustLevel, is_instruction: bool, actor: str, raw_input_id: uuid.UUID | None = None, created_by_key_id: uuid.UUID | None = None, respect_trust_comparison: bool = True, exclude_memory_id: uuid.UUID | None = None) -> tuple[Memory | None, Literal["active", "quarantined", "duplicate"]]`
- `ingest_memories(db: Session, *, principal: Principal, provider: LLMProvider, content: str, source: SourceType, container_tag: str = "default") -> AddMemoryResult`

Part 5 & S1–S3 implementation excerpts:
```python
def find_supersession_candidates(
    db: Session,
    user_id: uuid.UUID,
    container_tag: str,
    embedding: list[float],
    *,
    exclude_memory_id: uuid.UUID | None = None,
) -> list[Memory]:
    """Rule S1 & T11: Return up to 5 active same-user/container memories with cosine sim >= 0.80."""
    distance = Memory.embedding.cosine_distance(embedding)
    stmt = (
        select(Memory)
        .where(
            Memory.user_id == user_id,
            Memory.container_tag == container_tag,
            Memory.status == "active",
            distance <= SUPERSESSION_MAX_COSINE_DISTANCE,
        )
        .order_by(distance.asc())
        .limit(SUPERSESSION_CANDIDATE_LIMIT)
    )
    if exclude_memory_id is not None:
        stmt = stmt.where(Memory.id != exclude_memory_id)
    return list(db.execute(stmt).scalars().all())
```

```python
    if initial_status == "quarantined":
        # T5: Quarantined facts skip S1-S3 completely.
        quarantined_mem = Memory(..., status="quarantined", ...)
```

## `server/tests/test_schema.py` (377 lines — Pre-Step 4 change)

- Added `hide_parameters=True` to `create_engine(migration_url, hide_parameters=True)` in `test_alembic_upgrade_downgrade_cycle()`.

## `server/tests/test_policy.py` (312 lines — Pre-Step 4 additions)

- Updated `NORMALIZATION_CASES` for punctuation-run normalization and added `"1. Remember..."`, `"2) Always..."`, `"a) Ignore..."`, `"Remember..."`, `"# Remember..."`, `"(Remember...)"`, `"ignore-previous"`, `"ignore. previous"`, `"1. User prefers dark mode."`, `"A user prefers Python 3.12."`.

## `server/tests/test_keys.py` (393 lines — Pre-Step 4 additions)

- Added `test_unexpected_exception_returns_fixed_500_and_sanitizes_uvicorn_logs_t10(caplog: pytest.LogCaptureFixture) -> None` (Rule T10).

## `server/tests/test_write_path.py` (1261 lines — summary & signatures)

- `test_chunk_content_blank_lines_and_oversized_paragraph()`
- `test_add_validation_empty_invalid_tag_and_too_large_content(bad_content)`
- `test_add_validation_empty_invalid_tag_and_too_large(db_session)`
- `test_add_embeds_all_facts_in_single_call_and_enforces_20_cap_and_300_drop(db_session)`
- `test_extraction_failure_keeps_raw_input_and_creates_no_memories(db_session)`
- `test_add_source_capped_by_key_ceiling_t1(db_session)`
- `test_add_eligibility_medium_high_and_instruction_t2_t3(db_session)`
- `test_quarantined_fact_skips_supersession_and_corroboration_t5(db_session)`
- `test_duplicate_corroborates_without_raising_trust_t6_s2(db_session)`
- `test_supersession_similarity_threshold_top5_and_scoping_s1_t11(db_session)`
- `test_contradiction_supersedes_equal_or_higher_and_quarantines_lower_s3(db_session)`
- `test_multi_candidate_contradiction_s3(db_session)`
- `test_forget_memory_ceiling_cross_user_and_events_preserved_t8_t11_s5(db_session)`
- `test_memory_events_never_contain_fact_text_t10(db_session)`
- `test_advisory_lock_serializes_concurrent_adds_same_container(db_engine)`
