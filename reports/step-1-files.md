# Step 1 Files Bundle

Includes all files created or changed in Pre-Step 1 and Step 1.

## `docker-compose.yml` (22 lines)

```yaml
name: cairn

services:
  db:
    image: pgvector/pgvector:pg16
    environment:
      POSTGRES_USER: cairn
      POSTGRES_PASSWORD: cairn
      POSTGRES_DB: cairn
    ports:
      - "127.0.0.1:5432:5432"
    volumes:
      - pgdata:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U cairn -d cairn"]
      interval: 5s
      timeout: 5s
      retries: 10
      start_period: 5s

volumes:
  pgdata:
```

## `.env.example` (14 lines)

```dotenv
ENV=dev
BASE_URL=http://localhost:8787
DATABASE_URL=postgresql+psycopg://cairn:cairn@localhost:5432/cairn
# Generate a secret: python3 -c "import secrets; print(secrets.token_urlsafe(32))"
SESSION_SECRET=replace-with-a-random-secret-at-least-32-chars
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=
LLM_PROVIDER=ollama
OLLAMA_BASE_URL=http://localhost:11434
EMBED_MODEL=nomic-embed-text
EMBED_DIM=768
EXTRACT_MODEL=llama3.2
KEY_PREFIX=ck
PRODUCT_NAME=Cairn
```

## `server/app/config.py` (52 lines)

```python
"""Application configuration and startup validation."""

from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

EXPECTED_EMBED_DIM = 768
PLACEHOLDER_SESSION_SECRET = "replace-with-a-random-secret-at-least-32-chars"


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables and .env files."""

    model_config = SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore")

    ENV: Literal["dev", "prod"] = "dev"
    BASE_URL: str = "http://localhost:8787"
    DATABASE_URL: str = "postgresql+psycopg://cairn:cairn@localhost:5432/cairn"
    SESSION_SECRET: str = Field(min_length=32)
    GOOGLE_CLIENT_ID: str | None = None
    GOOGLE_CLIENT_SECRET: str | None = None
    LLM_PROVIDER: Literal["ollama", "fake"] = "ollama"
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    EMBED_MODEL: str = "nomic-embed-text"
    EMBED_DIM: int = EXPECTED_EMBED_DIM
    EXTRACT_MODEL: str = "llama3.2"
    KEY_PREFIX: str = "ck"
    PRODUCT_NAME: str = "Cairn"

    @model_validator(mode="after")
    def reject_placeholder_secret_in_prod(self) -> Self:
        """Reject the .env.example placeholder SESSION_SECRET when ENV is prod."""
        if self.ENV == "prod" and self.SESSION_SECRET == PLACEHOLDER_SESSION_SECRET:
            raise ValueError("SESSION_SECRET must not use the .env.example placeholder in prod.")
        return self


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()


def validate_startup_settings(settings: Settings) -> None:
    """Validate critical invariants that must hold at server startup."""
    if settings.EMBED_DIM != EXPECTED_EMBED_DIM:
        raise RuntimeError(
            f"EMBED_DIM must be {EXPECTED_EMBED_DIM} to match database vector(768) schema; "
            f"got {settings.EMBED_DIM}."
        )
```

## `DECISIONS.md` (27 lines)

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
```

## `BUILD_LOG.md` (17 lines)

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
    engine = create_engine(url, pool_pre_ping=True)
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

## `server/app/models.py` (280 lines)

```python
"""SQLAlchemy ORM models for Cairn."""

import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.config import EXPECTED_EMBED_DIM
from app.db import Base

CONTAINER_TAG_PATTERN = "^[A-Za-z0-9._:-]{1,64}$"
TRUST_LEVELS = ("low", "medium", "high")
KEY_KINDS = ("assistant", "app")
SOURCE_TYPES = (
    "user_message",
    "user_document",
    "assistant_inference",
    "tool_output",
    "web_page",
)
MEMORY_KINDS = ("stable", "recent")
MEMORY_STATUSES = ("active", "quarantined", "superseded", "rejected")
MEMORY_EVENT_TYPES = (
    "created",
    "quarantined",
    "corroborated",
    "superseded",
    "approved",
    "rejected",
    "forgotten",
)


def _in_check(column: str, values: tuple[str, ...]) -> str:
    """Build a PostgreSQL IN check expression from fixed string constants."""
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


class User(Base):
    """Authenticated user account identified by Google subject."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    google_sub: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    email: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class ApiKey(Base):
    """User-scoped API key with a fixed trust ceiling."""

    __tablename__ = "api_keys"
    __table_args__ = (
        CheckConstraint(_in_check("kind", KEY_KINDS), name="ck_api_keys_kind"),
        CheckConstraint(_in_check("max_trust", TRUST_LEVELS), name="ck_api_keys_max_trust"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    max_trust: Mapped[str] = mapped_column(Text, nullable=False)
    key_prefix: Mapped[str] = mapped_column(Text, nullable=False)
    key_hash: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RawInput(Base):
    """Submitted raw input payload before or alongside fact extraction."""

    __tablename__ = "raw_inputs"
    __table_args__ = (
        CheckConstraint(
            f"container_tag ~ '{CONTAINER_TAG_PATTERN}'",
            name="ck_raw_inputs_container_tag",
        ),
        CheckConstraint(
            _in_check("declared_source", SOURCE_TYPES),
            name="ck_raw_inputs_declared_source",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    container_tag: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    declared_source: Mapped[str] = mapped_column(Text, nullable=False)
    key_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("api_keys.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class Memory(Base):
    """Extracted memory fact with embedding, full-text vector, and trust metadata."""

    __tablename__ = "memories"
    __table_args__ = (
        CheckConstraint(
            f"container_tag ~ '{CONTAINER_TAG_PATTERN}'",
            name="ck_memories_container_tag",
        ),
        CheckConstraint(
            "char_length(fact) >= 1 AND char_length(fact) <= 300",
            name="ck_memories_fact_length",
        ),
        CheckConstraint(_in_check("kind", MEMORY_KINDS), name="ck_memories_kind"),
        CheckConstraint(_in_check("source", SOURCE_TYPES), name="ck_memories_source"),
        CheckConstraint(
            _in_check("declared_trust", TRUST_LEVELS), name="ck_memories_declared_trust"
        ),
        CheckConstraint(
            _in_check("effective_trust", TRUST_LEVELS),
            name="ck_memories_effective_trust",
        ),
        CheckConstraint(_in_check("status", MEMORY_STATUSES), name="ck_memories_status"),
        Index("ix_memories_user_container_status", "user_id", "container_tag", "status"),
        Index(
            "ix_memories_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_memories_tsv_gin", "tsv", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    container_tag: Mapped[str] = mapped_column(Text, nullable=False)
    fact: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(EXPECTED_EMBED_DIM), nullable=False)
    tsv: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('english', fact)", persisted=True),
        nullable=False,
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    declared_trust: Mapped[str] = mapped_column(Text, nullable=False)
    effective_trust: Mapped[str] = mapped_column(Text, nullable=False)
    is_instruction: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    superseded_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("memories.id", ondelete="SET NULL"),
        nullable=True,
    )
    corroboration_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    raw_input_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("raw_inputs.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_by_key_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("api_keys.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
        onupdate=func.now(),
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by_user: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )


class MemoryEvent(Base):
    """Audit event log for memory lifecycle transitions without storing fact content."""

    __tablename__ = "memory_events"
    __table_args__ = (
        CheckConstraint(_in_check("event", MEMORY_EVENT_TYPES), name="ck_memory_events_event"),
        Index("ix_memory_events_user_memory", "user_id", "memory_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    memory_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("memories.id", ondelete="SET NULL"),
        nullable=True,
    )
    event: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
```

## `server/alembic.ini` (149 lines)

```ini
# A generic, single database configuration.

[alembic]
# path to migration scripts.
# this is typically a path given in POSIX (e.g. forward slashes)
# format, relative to the token %(here)s which refers to the location of this
# ini file
script_location = migrations

# template used to generate migration file names; The default value is %%(rev)s_%%(slug)s
# Uncomment the line below if you want the files to be prepended with date and time
# see https://alembic.sqlalchemy.org/en/latest/tutorial.html#editing-the-ini-file
# for all available tokens
# file_template = %%(year)d_%%(month).2d_%%(day).2d_%%(hour).2d%%(minute).2d-%%(rev)s_%%(slug)s
# Or organize into date-based subdirectories (requires recursive_version_locations = true)
# file_template = %%(year)d/%%(month).2d/%%(day).2d_%%(hour).2d%%(minute).2d_%%(second).2d_%%(rev)s_%%(slug)s

# sys.path path, will be prepended to sys.path if present.
# defaults to the current working directory.  for multiple paths, the path separator
# is defined by "path_separator" below.
prepend_sys_path = .


# timezone to use when rendering the date within the migration file
# as well as the filename.
# If specified, requires the tzdata library which can be installed by adding
# `alembic[tz]` to the pip requirements.
# string value is passed to ZoneInfo()
# leave blank for localtime
# timezone =

# max length of characters to apply to the "slug" field
# truncate_slug_length = 40

# set to 'true' to run the environment during
# the 'revision' command, regardless of autogenerate
# revision_environment = false

# set to 'true' to allow .pyc and .pyo files without
# a source .py file to be detected as revisions in the
# versions/ directory
# sourceless = false

# version location specification; This defaults
# to <script_location>/versions.  When using multiple version
# directories, initial revisions must be specified with --version-path.
# The path separator used here should be the separator specified by "path_separator"
# below.
# version_locations = %(here)s/bar:%(here)s/bat:%(here)s/alembic/versions

# path_separator; This indicates what character is used to split lists of file
# paths, including version_locations and prepend_sys_path within configparser
# files such as alembic.ini.
# The default rendered in new alembic.ini files is "os", which uses os.pathsep
# to provide os-dependent path splitting.
#
# Note that in order to support legacy alembic.ini files, this default does NOT
# take place if path_separator is not present in alembic.ini.  If this
# option is omitted entirely, fallback logic is as follows:
#
# 1. Parsing of the version_locations option falls back to using the legacy
#    "version_path_separator" key, which if absent then falls back to the legacy
#    behavior of splitting on spaces and/or commas.
# 2. Parsing of the prepend_sys_path option falls back to the legacy
#    behavior of splitting on spaces, commas, or colons.
#
# Valid values for path_separator are:
#
# path_separator = :
# path_separator = ;
# path_separator = space
# path_separator = newline
#
# Use os.pathsep. Default configuration used for new projects.
path_separator = os

# set to 'true' to search source files recursively
# in each "version_locations" directory
# new in Alembic version 1.10
# recursive_version_locations = false

# the output encoding used when revision files
# are written from script.py.mako
# output_encoding = utf-8

# database URL.  This is consumed by the user-maintained env.py script only.
# other means of configuring database URLs may be customized within the env.py
# file.
sqlalchemy.url = postgresql+psycopg://cairn:cairn@localhost:5432/cairn


[post_write_hooks]
# post_write_hooks defines scripts or Python functions that are run
# on newly generated revision scripts.  See the documentation for further
# detail and examples

# format using "black" - use the console_scripts runner, against the "black" entrypoint
# hooks = black
# black.type = console_scripts
# black.entrypoint = black
# black.options = -l 79 REVISION_SCRIPT_FILENAME

# lint with attempts to fix using "ruff" - use the module runner, against the "ruff" module
# hooks = ruff
# ruff.type = module
# ruff.module = ruff
# ruff.options = check --fix REVISION_SCRIPT_FILENAME

# Alternatively, use the exec runner to execute a binary found on your PATH
# hooks = ruff
# ruff.type = exec
# ruff.executable = ruff
# ruff.options = check --fix REVISION_SCRIPT_FILENAME

# Logging configuration.  This is also consumed by the user-maintained
# env.py script only.
[loggers]
keys = root,sqlalchemy,alembic

[handlers]
keys = console

[formatters]
keys = generic

[logger_root]
level = WARNING
handlers = console
qualname =

[logger_sqlalchemy]
level = WARNING
handlers =
qualname = sqlalchemy.engine

[logger_alembic]
level = INFO
handlers =
qualname = alembic

[handler_console]
class = StreamHandler
args = (sys.stderr,)
level = NOTSET
formatter = generic

[formatter_generic]
format = %(levelname)-5.5s [%(name)s] %(message)s
datefmt = %H:%M:%S
```

## `server/migrations/env.py` (60 lines)

```python
"""Alembic migration environment."""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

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

## `server/migrations/script.py.mako` (28 lines)

```mako
"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${create_date}

"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
${imports if imports else ""}

# revision identifiers, used by Alembic.
revision: str = ${repr(up_revision)}
down_revision: str | Sequence[str] | None = ${repr(down_revision)}
branch_labels: str | Sequence[str] | None = ${repr(branch_labels)}
depends_on: str | Sequence[str] | None = ${repr(depends_on)}


def upgrade() -> None:
    """Upgrade schema."""
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    """Downgrade schema."""
    ${downgrades if downgrades else "pass"}
```

## `server/migrations/versions/0001_initial_schema.py` (307 lines — summary & signatures)

Hand-written Alembic revision `0001` (`down_revision = None`).

```python
def upgrade() -> None:
    """Create pgvector extension, tables, constraints, and indexes."""
```
- Executes `CREATE EXTENSION IF NOT EXISTS vector`
- Creates tables:
  - `users`: `id` (`UUID`, `gen_random_uuid()`), `google_sub` (`unique`), `email`, `name`, `created_at`
  - `api_keys`: `id`, `user_id` (`ON DELETE CASCADE`), `name`, `kind` (`ck_api_keys_kind`), `max_trust` (`ck_api_keys_max_trust`), `key_prefix`, `key_hash` (`unique`), `created_at`, `last_used_at`, `revoked_at`
  - `raw_inputs`: `id`, `user_id` (`ON DELETE CASCADE`), `container_tag` (`ck_raw_inputs_container_tag`), `content`, `declared_source` (`ck_raw_inputs_declared_source`), `key_id` (`ON DELETE SET NULL`), `created_at`
  - `memories`: `id`, `user_id` (`ON DELETE CASCADE`), `container_tag` (`ck_memories_container_tag`), `fact` (`ck_memories_fact_length` `1..300`), `kind` (`ck_memories_kind`), `embedding` (`Vector(EXPECTED_EMBED_DIM)` = `vector(768)`), `tsv` (`TSVECTOR`, `Computed("to_tsvector('english', fact)", persisted=True)`), `source`, `declared_trust`, `effective_trust`, `is_instruction`, `status`, `superseded_by` (`ON DELETE SET NULL`), `corroboration_count`, `raw_input_id`, `created_by_key_id`, `created_at`, `updated_at`, `approved_at`, `approved_by_user`
  - `memory_events`: `id` (`BigInteger` `BIGSERIAL`), `user_id` (`ON DELETE CASCADE`), `memory_id` (`ON DELETE SET NULL`), `event` (`ck_memory_events_event`), `actor`, `detail` (`JSONB`), `created_at`
- Creates indexes:
  - `ix_memories_user_container_status` on `(user_id, container_tag, status)`
  - `ix_memories_embedding_hnsw` (`USING hnsw (embedding vector_cosine_ops)`)
  - `ix_memories_tsv_gin` (`USING gin (tsv)`)
  - `ix_memory_events_user_memory` on `(user_id, memory_id)`

```python
def downgrade() -> None:
    """Drop indexes, tables, and pgvector extension in reverse order."""
```
- Drops all four indexes and five tables in reverse dependency order, then executes `DROP EXTENSION IF EXISTS vector`.

## `server/tests/__init__.py` (1 line)

```python
"""Test suite for Cairn server."""
```

## `server/tests/conftest.py` (107 lines)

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
    engine = create_engine(maintenance_url, isolation_level="AUTOCOMMIT")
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
    """Truncate all application tables in the test database."""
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

## `server/tests/test_schema.py` (378 lines — summary & signatures)

Helpers and test functions:
- `_unit_embedding(active_index: int = 0) -> list[float]`
- `_make_user(db_session: Session, suffix: str | None = None) -> User`
- `_make_memory(user_id: uuid.UUID, *, container_tag: str = "default", fact: str = ..., ...) -> Memory`
- `test_alembic_upgrade_downgrade_cycle() -> None`: Verifies `upgrade head` -> `downgrade base` -> `upgrade head` on `cairn_test_migration`, asserting tables, HNSW/GIN/composite indexes, `vector(768)` and `tsvector` types, and `is_generated = 'ALWAYS'`.
- `test_memories_fact_length_constraint(db_session: Session) -> None`: Verifies `""` and 301-char `fact` fail `IntegrityError`, while 300-char `fact` succeeds.
- `test_memories_status_constraint(db_session: Session) -> None`: Verifies `"pending"` fails `IntegrityError` and all 4 valid statuses succeed.
- `test_other_check_constraints(db_session: Session) -> None`: Verifies invalid `api_keys.{kind,max_trust}`, `memories.{kind,source,declared_trust,effective_trust,container_tag}`, `raw_inputs.{declared_source,container_tag}`, and `memory_events.event` raise `IntegrityError`.
- `test_unique_key_hash_and_google_sub(db_session: Session) -> None`: Verifies uniqueness of `users.google_sub` and `api_keys.key_hash`.
- `test_generated_tsvector_vector_roundtrip_and_event_set_null(db_session: Session) -> None`: Verifies `tsv @@ websearch_to_tsquery('english', :query)`, 768-dim embedding round-trip and `<=>` cosine distance ordering, and `memory_events.memory_id` `ON DELETE SET NULL` behavior when a `Memory` row is deleted.
