# Step 5 Files Bundle

Includes all files created or changed in Pre-Step 5 and Step 5.

## `DECISIONS.md` (81 lines)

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

## Pre-Step 5 Fixes
- **Split Forget Entrypoints (`forget_as_key` / `forget_as_console`)**: Replaced `forget_memory(..., key_ceiling=None)` with `forget_as_key(db, principal=..., memory_id=...)` (always enforcing T8 and T11) and `forget_as_console(db, user_id=..., memory_id=...)` (enforcing T11 without key ceiling), sharing `_load_user_memory` and `_delete_memory_with_event` with no optional ceiling parameter.
- **`AddMemoryResult.truncated` Flag**: Added `truncated: bool = False` to `AddMemoryResult` and set it `True` in `ingest_memories` whenever the `MAX_FACTS_PER_ADD` (20) cap stops extraction or drops remaining facts.
- **Short-Circuit Duplicate Judging**: `resolve_and_store_active_fact` breaks immediately on the first `"duplicate"` verdict (since S2 corroborates once without inserting or superseding), while still judging all candidates when no duplicate occurs.
- **Quarantine Reason Precedence**: `ingest_memories` always records `"reason": "low_effective_trust"` whenever `effective_trust == "low"` (even if `is_instruction` is `True`), reserving `"instruction_requires_high_trust"` for `effective_trust == "medium"` with `is_instruction=True`.
- **Mid-Judgement Rollback & S1 Boundary Tests**: Added tests verifying mid-batch `judge` `LLMUnavailableError` rolls back memories/events while preserving `raw_inputs`, distinct validation test names, and exact S1 similarity boundaries (`0.80` included vs `0.79` excluded).

## Step 5 — Read Path
- **HNSW Filtered Scan Recall (`pgvector 0.8.7` EXPLAIN Verification)**: Built a multi-user fixture (`300` User B rows near the query vector and `100` User A rows further away, `ANALYZE memories`, `enable_seqscan = off`, `ix_memories_user_container_status` absent) and ran `EXPLAIN` on the filtered `user_id`/`container_tag`/`status` cosine query. With default `hnsw.ef_search = 40`, `Index Scan using ix_memories_embedding_hnsw` returned `0` rows for User A because User B's rows exhausted the `ef_search` budget. With `SET LOCAL hnsw.iterative_scan = strict_order`, the HNSW scan returned all `50` requested User A rows. Therefore `search_memories` executes `SET LOCAL hnsw.iterative_scan = strict_order` before the vector candidate query while scoping strictly by `(user_id, container_tag, status)` in SQL.
- **`nomic-embed-text` Task Prefixes**: Verified against the `nomic-ai/nomic-embed-text-v1.5` and Ollama `nomic-embed-text` model cards that asymmetric retrieval uses `"search_document: "` for stored facts and `"search_query: "` for search queries. Added `prepare_embed_texts(texts, *, task, provider)` in `app/memory/search.py` (used by `ingest_memories` with `task="search_document"` and `search_memories` with `task="search_query"`), applying prefixes only when `isinstance(provider, OllamaProvider)` and `"nomic-embed-text" in provider.embed_model` so `FakeProvider` word-overlap hashing and direct `OllamaProvider.embed` tests stay unskewed.
- **Hybrid RRF Scoring & Deterministic Tie-Breaking**: Vector and keyword (`websearch_to_tsquery('english', q)` + `ts_rank_cd`) pools each return up to `50` user/container/status-scoped candidates ordered with `Memory.id.asc()` tie-breaker, fused via RRF (`k = 60`), weighted by trust (`high=1.0`, `medium=0.9`, `low=0.6`) and recency `max(0.5, exp(-age_days / 180.0))`, and sorted deterministically by `(final, created_at_utc, str(id))`.
- **Profile Window & Status Filtering**: `get_profile` enforces `status == "active"` (Rule T4), `user_id` + `container_tag` scoping (Rule T11), limit `20` newest-first for `static` (`kind='stable'`) and `dynamic` (`kind='recent'` within last `30` days).
```

## `BUILD_LOG.md` (45 lines)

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

## Step 5 — Read Path
- **Date:** 2026-11-28
- **Branch:** `app-build`
- **Sub-agents:** 5A (Search), 5B (Profile), 5C (Tests)
- **Built:** Pre-Step 5 fixes (`forget_as_key`/`forget_as_console`, `AddMemoryResult.truncated`, short-circuit first duplicate in `resolve_and_store_active_fact`, `low_effective_trust` reason precedence, mid-batch `judge` rollback & `0.80`/`0.79` boundary tests), hybrid pgvector + tsvector RRF search (`app/memory/search.py`) with `SET LOCAL hnsw.iterative_scan = strict_order` and `nomic-embed-text` task prefixes (`prepare_embed_texts`), search/profile schemas (`app/memory/schemas.py`), `search_memories`/`get_profile` service functions (`app/memory/service.py`), and search/profile/scoping/HNSW tests (`tests/test_search.py`).
- **Verified:** `EXPLAIN` multi-user HNSW test (`0` rows without `iterative_scan` vs `50` rows with `strict_order`), `ruff check`, `ruff format --check`, `mypy app migrations tests scripts`, and `pytest -q` (`198 passed`).
```

## `server/app/memory/schemas.py` (174 lines)

```python
"""Pydantic v2 request, response, and service schemas for memory write and read operations."""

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
MAX_SEARCH_LIMIT = 50
DEFAULT_SEARCH_LIMIT = 10
PROFILE_ITEM_LIMIT = 20
PROFILE_DYNAMIC_DAYS = 30


def _validate_container_tag_value(value: str) -> str:
    """Validate container_tag against the 1..64 allowed character pattern."""
    if CONTAINER_TAG_RE.fullmatch(value) is None:
        raise ValueError(f"container_tag must match {CONTAINER_TAG_PATTERN}")
    return value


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
        return _validate_container_tag_value(value)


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
    truncated: bool = False


class MemoryEventItem(BaseModel):
    """Serialized memory lifecycle audit event without fact content."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    memory_id: uuid.UUID | None
    event: str
    actor: str
    detail: dict[str, Any]
    created_at: datetime


class SearchRequest(BaseModel):
    """Caller payload for hybrid semantic + full-text memory search."""

    q: str = Field(min_length=1)
    container_tag: str = Field(default="default")
    limit: int = Field(default=DEFAULT_SEARCH_LIMIT, ge=1, le=MAX_SEARCH_LIMIT)
    include_unverified: bool = False

    @field_validator("q")
    @classmethod
    def validate_q_not_blank(cls, value: str) -> str:
        """Reject whitespace-only search queries without echoing caller text."""
        if not value.strip():
            raise ValueError("q must not be empty or whitespace only.")
        return value

    @field_validator("container_tag")
    @classmethod
    def validate_container_tag(cls, value: str) -> str:
        """Validate container_tag against the 1..64 allowed character pattern."""
        return _validate_container_tag_value(value)


class SearchWhy(BaseModel):
    """Per-result scoring breakdown for hybrid RRF, trust, and recency ranking."""

    vector_rank: int | None
    keyword_rank: int | None
    rrf: float
    trust_weight: float
    recency_factor: float
    final: float


class SearchMemoryItem(BaseModel):
    """Single ranked memory item returned from hybrid search."""

    id: uuid.UUID
    fact: str
    kind: FactKind
    source: SourceType
    trust: TrustLevel
    status: MemoryStatus
    unverified: bool
    is_instruction: bool = False
    created_at: datetime
    score: float
    why: SearchWhy


class SearchResult(BaseModel):
    """Response payload for memory search queries."""

    memories: list[SearchMemoryItem]


class ProfileMemoryItem(BaseModel):
    """Active memory item included in a user's static or dynamic profile."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    fact: str
    kind: FactKind
    source: SourceType
    trust: TrustLevel
    status: MemoryStatus
    created_at: datetime


class ProfileResult(BaseModel):
    """Static (stable) and dynamic (recent) user profile memory slices."""

    static: list[ProfileMemoryItem]
    dynamic: list[ProfileMemoryItem]
```

## `server/app/memory/search.py` (177 lines)

```python
"""Hybrid semantic (pgvector) + full-text (tsvector) search and RRF ranking."""

import math
import uuid
from datetime import UTC, datetime
from typing import Literal, cast

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.errors import InvalidRequestError
from app.memory.policy import MemoryStatus, SourceType, TrustLevel
from app.memory.schemas import (
    CONTAINER_TAG_RE,
    DEFAULT_SEARCH_LIMIT,
    MAX_SEARCH_LIMIT,
    SearchMemoryItem,
    SearchResult,
    SearchWhy,
)
from app.models import Memory
from app.providers.base import ExtractionFailedError, FactKind, LLMProvider
from app.providers.ollama import OllamaProvider

RRF_K = 60
CANDIDATE_POOL_SIZE = 50
RECENCY_HALFLIFE_DAYS = 180.0
MIN_RECENCY_FACTOR = 0.5
TRUST_WEIGHTS: dict[TrustLevel, float] = {
    "high": 1.0,
    "medium": 0.9,
    "low": 0.6,
}

_NOMIC_TASK_PREFIXES: tuple[str, ...] = ("search_document: ", "search_query: ")


def prepare_embed_texts(
    texts: list[str],
    *,
    task: Literal["search_document", "search_query"],
    provider: LLMProvider,
) -> list[str]:
    """Apply nomic-embed-text task prefixes only for OllamaProvider using nomic-embed-text."""
    if isinstance(provider, OllamaProvider) and "nomic-embed-text" in provider.embed_model:
        prefix = f"{task}: "
        return [
            item if item.startswith(_NOMIC_TASK_PREFIXES) else f"{prefix}{item}" for item in texts
        ]
    return texts


def _validate_search_inputs(q: str, container_tag: str, limit: int) -> None:
    """Validate search inputs without echoing query text (Rule T10)."""
    if not q or not q.strip():
        raise InvalidRequestError("q must not be empty or whitespace only.")
    if CONTAINER_TAG_RE.fullmatch(container_tag) is None:
        raise InvalidRequestError("Invalid container_tag.")
    if isinstance(limit, bool) or limit < 1 or limit > MAX_SEARCH_LIMIT:
        raise InvalidRequestError(f"limit must be between 1 and {MAX_SEARCH_LIMIT}.")


def _ensure_utc(value: datetime) -> datetime:
    """Normalize a datetime to UTC-aware for safe age arithmetic."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def search_memories(
    db: Session,
    *,
    provider: LLMProvider,
    user_id: uuid.UUID,
    q: str,
    container_tag: str = "default",
    limit: int = DEFAULT_SEARCH_LIMIT,
    include_unverified: bool = False,
    now: datetime | None = None,
) -> SearchResult:
    """Execute user-scoped hybrid vector + full-text search with RRF, trust, and recency."""
    _validate_search_inputs(q, container_tag, limit)

    allowed_statuses: tuple[MemoryStatus, ...] = (
        ("active", "quarantined") if include_unverified else ("active",)
    )

    embed_inputs = prepare_embed_texts([q], task="search_query", provider=provider)
    embeddings = provider.embed(embed_inputs)
    if not embeddings:
        raise ExtractionFailedError("Embedding provider returned no vectors.")
    query_vec = embeddings[0]

    # Ensure pgvector HNSW filtered scans do not drop same-user matches when other users
    # dominate global nearest neighbors (Rule T11).
    db.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))

    vector_stmt = (
        select(Memory)
        .where(
            Memory.user_id == user_id,
            Memory.container_tag == container_tag,
            Memory.status.in_(allowed_statuses),
        )
        .order_by(Memory.embedding.cosine_distance(query_vec).asc(), Memory.id.asc())
        .limit(CANDIDATE_POOL_SIZE)
    )
    vector_candidates = list(db.execute(vector_stmt).scalars().all())

    tsq = func.websearch_to_tsquery("english", q)
    keyword_stmt = (
        select(Memory)
        .where(
            Memory.user_id == user_id,
            Memory.container_tag == container_tag,
            Memory.status.in_(allowed_statuses),
            Memory.tsv.op("@@")(tsq),
        )
        .order_by(func.ts_rank_cd(Memory.tsv, tsq).desc(), Memory.id.asc())
        .limit(CANDIDATE_POOL_SIZE)
    )
    keyword_candidates = list(db.execute(keyword_stmt).scalars().all())

    vector_ranks: dict[uuid.UUID, int] = {
        mem.id: rank for rank, mem in enumerate(vector_candidates, start=1)
    }
    keyword_ranks: dict[uuid.UUID, int] = {
        mem.id: rank for rank, mem in enumerate(keyword_candidates, start=1)
    }

    candidates_by_id: dict[uuid.UUID, Memory] = {}
    for mem in vector_candidates:
        candidates_by_id[mem.id] = mem
    for mem in keyword_candidates:
        candidates_by_id.setdefault(mem.id, mem)

    current_time = _ensure_utc(now if now is not None else datetime.now(UTC))

    scored: list[tuple[tuple[float, datetime, str], SearchMemoryItem]] = []
    for mem_id, mem in candidates_by_id.items():
        v_rank = vector_ranks.get(mem_id)
        k_rank = keyword_ranks.get(mem_id)
        rrf = (1.0 / (RRF_K + v_rank) if v_rank is not None else 0.0) + (
            1.0 / (RRF_K + k_rank) if k_rank is not None else 0.0
        )

        trust_level = cast(TrustLevel, mem.effective_trust)
        trust_weight = TRUST_WEIGHTS[trust_level]
        created_at_utc = _ensure_utc(mem.created_at)
        age_days = max(0.0, (current_time - created_at_utc).total_seconds() / 86400.0)
        recency_factor = max(MIN_RECENCY_FACTOR, math.exp(-age_days / RECENCY_HALFLIFE_DAYS))
        final = rrf * trust_weight * recency_factor

        item = SearchMemoryItem(
            id=mem.id,
            fact=mem.fact,
            kind=cast(FactKind, mem.kind),
            source=cast(SourceType, mem.source),
            trust=trust_level,
            status=cast(MemoryStatus, mem.status),
            unverified=(mem.status == "quarantined"),
            is_instruction=mem.is_instruction,
            created_at=mem.created_at,
            score=final,
            why=SearchWhy(
                vector_rank=v_rank,
                keyword_rank=k_rank,
                rrf=rrf,
                trust_weight=trust_weight,
                recency_factor=recency_factor,
                final=final,
            ),
        )
        scored.append(((final, created_at_utc, str(mem.id)), item))

    scored.sort(key=lambda entry: entry[0], reverse=True)
    return SearchResult(memories=[item for _, item in scored[:limit]])
```

## `server/app/memory/service.py` (190 lines)

```python
"""High-level memory business-logic service called by API routes, MCP tools, and console."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.keys import Principal
from app.errors import ForbiddenByTrustError, InvalidRequestError, NotFoundError
from app.memory.pipeline import ingest_memories
from app.memory.policy import MemoryStatus, SourceType, TrustLevel, can_key_forget
from app.memory.schemas import (
    CONTAINER_TAG_RE,
    DEFAULT_SEARCH_LIMIT,
    PROFILE_DYNAMIC_DAYS,
    PROFILE_ITEM_LIMIT,
    AddMemoryResult,
    ProfileMemoryItem,
    ProfileResult,
    SearchResult,
)
from app.memory.search import search_memories as _search_memories
from app.models import Memory, MemoryEvent
from app.providers.base import FactKind, LLMProvider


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


def _load_user_memory(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
) -> Memory:
    """Load a memory scoped by user_id (Rule T11), raising 404 NotFoundError if absent."""
    memory = db.execute(
        select(Memory).where(Memory.id == memory_id, Memory.user_id == user_id)
    ).scalar_one_or_none()
    if memory is None:
        raise NotFoundError("Memory not found.")
    return memory


def _delete_memory_with_event(
    db: Session,
    memory: Memory,
    *,
    actor: str,
) -> None:
    """Record a content-free forgotten event, hard-delete the memory row (S5), and commit."""
    db.add(
        MemoryEvent(
            user_id=memory.user_id,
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


def forget_as_key(
    db: Session,
    *,
    principal: Principal,
    memory_id: uuid.UUID,
) -> None:
    """Hard-delete a user-owned memory for an API key, always enforcing T8 and T11."""
    memory = _load_user_memory(db, user_id=principal.user_id, memory_id=memory_id)
    if not can_key_forget(principal.max_trust, cast(TrustLevel, memory.effective_trust)):
        raise ForbiddenByTrustError("API key trust ceiling cannot forget this memory.")
    _delete_memory_with_event(db, memory, actor=f"key:{principal.key_id}")


def forget_as_console(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
) -> None:
    """Hard-delete any memory owned by the signed-in console user (T8, T11, S5)."""
    memory = _load_user_memory(db, user_id=user_id, memory_id=memory_id)
    _delete_memory_with_event(db, memory, actor=f"user:{user_id}")


def search_memories(
    db: Session,
    *,
    principal: Principal,
    provider: LLMProvider,
    q: str,
    container_tag: str = "default",
    limit: int = DEFAULT_SEARCH_LIMIT,
    include_unverified: bool = False,
    now: datetime | None = None,
) -> SearchResult:
    """Run hybrid memory search scoped to the authenticated principal's user_id (Rule T11)."""
    return _search_memories(
        db,
        provider=provider,
        user_id=principal.user_id,
        q=q,
        container_tag=container_tag,
        limit=limit,
        include_unverified=include_unverified,
        now=now,
    )


def _to_profile_item(row: Memory) -> ProfileMemoryItem:
    """Map an active Memory ORM row to a ProfileMemoryItem schema."""
    return ProfileMemoryItem(
        id=row.id,
        fact=row.fact,
        kind=cast(FactKind, row.kind),
        source=cast(SourceType, row.source),
        trust=cast(TrustLevel, row.effective_trust),
        status=cast(MemoryStatus, row.status),
        created_at=row.created_at,
    )


def get_profile(
    db: Session,
    *,
    user_id: uuid.UUID,
    container_tag: str = "default",
    now: datetime | None = None,
) -> ProfileResult:
    """Return user/container-scoped active stable and recent (30d) profile memories (T4, T11)."""
    if CONTAINER_TAG_RE.fullmatch(container_tag) is None:
        raise InvalidRequestError("Invalid container_tag.")

    if now is None:
        current_time = datetime.now(UTC)
    elif now.tzinfo is None:
        current_time = now.replace(tzinfo=UTC)
    else:
        current_time = now.astimezone(UTC)

    cutoff = current_time - timedelta(days=PROFILE_DYNAMIC_DAYS)
    base_filters = (
        Memory.user_id == user_id,
        Memory.container_tag == container_tag,
        Memory.status == "active",
    )
    static_stmt = (
        select(Memory)
        .where(*base_filters, Memory.kind == "stable")
        .order_by(Memory.created_at.desc(), Memory.id.desc())
        .limit(PROFILE_ITEM_LIMIT)
    )
    dynamic_stmt = (
        select(Memory)
        .where(*base_filters, Memory.kind == "recent", Memory.created_at >= cutoff)
        .order_by(Memory.created_at.desc(), Memory.id.desc())
        .limit(PROFILE_ITEM_LIMIT)
    )
    static_rows = db.execute(static_stmt).scalars().all()
    dynamic_rows = db.execute(dynamic_stmt).scalars().all()
    return ProfileResult(
        static=[_to_profile_item(row) for row in static_rows],
        dynamic=[_to_profile_item(row) for row in dynamic_rows],
    )
```

## `server/app/memory/pipeline.py` (519 lines — Pre-Step 5 & Step 5 updates)

- `resolve_and_store_active_fact`: breaks on first `"duplicate"` verdict while judging all candidates otherwise.
- `ingest_memories`: sets `truncated=True` when the 20-fact cap stops extraction or drops remaining facts; sets `reason = "low_effective_trust"` whenever `effective_trust == "low"` (even if `is_instruction=True`); calls `prepare_embed_texts([item.fact for item in kept_facts], task="search_document", provider=provider)` before `provider.embed(...)`.

## `server/tests/test_write_path.py` (1451 lines — Pre-Step 5 updates)

- Renamed validation tests to `test_add_rejects_blank_content` and `test_add_rejects_invalid_container_tag_source_and_oversized_content`.
- Updated cap test for `result.truncated` (`True` on cap, `False` on exact 20) and forget tests for `forget_as_key` / `forget_as_console`.
- Added `test_resolve_stops_judging_at_first_duplicate_and_judges_all_otherwise_s1_s2`, `test_judge_llm_unavailable_on_third_candidate_rolls_back_keeping_raw_input`, `test_low_effective_trust_instruction_uses_low_effective_trust_reason`, and `test_supersession_similarity_boundary_080_included_079_excluded_s1`.

## `server/tests/test_search.py` (871 lines — summary & signatures)

- `test_search_excludes_quarantined_by_default_and_labels_unverified_t4_t9(db_session)`
- `test_search_and_profile_scoped_by_user_and_container_t11(db_session)`
- `test_search_rrf_trust_recency_and_why_math(db_session)`
- `test_search_multi_user_hnsw_iterative_scan_finds_all_user_matches(db_session)`
- `test_nomic_embed_text_task_prefixes_and_non_nomic_passthrough(db_session)`
- `test_profile_static_dynamic_limits_and_30_day_window_t4(db_session)`
