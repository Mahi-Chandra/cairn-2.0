# Step 1 Report: Database

## 1. Summary

Completed the Pre-Step 1 security/Compose fixes (`127.0.0.1:5432` port binding, `name: cairn`, and rejecting the `.env.example` placeholder `SESSION_SECRET` when `ENV=prod`) and implemented the PostgreSQL + pgvector database layer: sync SQLAlchemy engine and models (`app/db.py`, `app/models.py`), hand-written Alembic migration (`0001_initial_schema.py`), and deterministic schema, constraint, and upgrade/downgrade tests (`tests/conftest.py`, `tests/test_schema.py`).

## 2. Files

### Pre-Step 1 Fixes (`041fa15`)
- Modified `docker-compose.yml`
- Modified `.env.example`
- Modified `server/app/config.py`
- Modified `DECISIONS.md`

### Sub-agent 1A (`143ab68`)
- Created `server/app/db.py`
- Created `server/app/models.py`

### Sub-agent 1B (`365c48f`)
- Created `server/alembic.ini`
- Created `server/migrations/env.py`
- Created `server/migrations/script.py.mako`
- Created `server/migrations/versions/0001_initial_schema.py`

### Sub-agent 1C (`3480643`)
- Created `server/tests/__init__.py`
- Created `server/tests/conftest.py`
- Created `server/tests/test_schema.py`

### Step 1 Report & Logs (Step Commit)
- Updated `DECISIONS.md`
- Updated `BUILD_LOG.md`
- Created `reports/step-1.md`
- Created `reports/step-1-files.md`
- Created `reports/step-1.diff`

## 3. Libraries checked

- `sqlalchemy==2.1.9`: Verified `DeclarativeBase`, `Mapped`, `mapped_column`, `Computed(..., persisted=True)` compiling to `GENERATED ALWAYS AS (...) STORED NOT NULL`, `BigInteger` `autoincrement=True` compiling to `BIGSERIAL`, `CheckConstraint`, `Index(..., postgresql_using="hnsw", postgresql_ops=...)`, `Index(..., postgresql_using="gin")`, `PoolEvents.connect`, `make_url`, and `URL.render_as_string(hide_password=False)`.
- `pgvector==0.5.1`: Inspected `pgvector.sqlalchemy.Vector` (`VECTOR`) and `pgvector.psycopg.register_vector` / `register_vector_info`. Verified `register_vector` raises `psycopg.ProgrammingError('vector type not found in the database')` if `TypeInfo.fetch(conn, "vector")` is `None`.
- `psycopg==3.3.9`: Inspected `psycopg.types.TypeInfo._fetch` behavior in `connect` event handling so `register_vector` only runs once the `vector` extension is present.
- `alembic==1.20.1`: Inspected `templates/generic/{alembic.ini.mako,env.py,script.py.mako}`, `alembic.config.Config`, and `alembic.command.{upgrade,downgrade}`.
- `pydantic==2.14.4`: Verified `@model_validator(mode="after")` with `Self` under `mypy --strict` and `pydantic.mypy`.
- `pytest==9.2.0`, `ruff==0.17.6`, `mypy==2.4.1`: Verified test execution, linting/formatting, and strict type checking across `app`, `migrations`, and `tests`.

## 4. Decisions

All recorded in `DECISIONS.md`:
- Bound Postgres to `127.0.0.1:5432:5432` and set `name: cairn` in `docker-compose.yml`.
- Added `@model_validator(mode="after")` rejecting `PLACEHOLDER_SESSION_SECRET` when `ENV=prod`, plus a `secrets.token_urlsafe(32)` command comment in `.env.example`.
- Guarded `pgvector.psycopg.register_vector` behind `TypeInfo.fetch(dbapi_conn, "vector") is not None` in `app/db.py` so connections to fresh DBs succeed before `CREATE EXTENSION IF NOT EXISTS vector`.
- Verified `sa.Computed("to_tsvector('english', fact)", persisted=True)` generates `GENERATED ALWAYS AS (to_tsvector('english', fact)) STORED NOT NULL`.
- Resolved `DATABASE_URL` via `os.environ.get("DATABASE_URL")` (fallback to `alembic.ini`) in `migrations/env.py` using `create_engine(..., poolclass=pool.NullPool)` so Alembic works without `SESSION_SECRET`.
- Made `raw_inputs.key_id` and `memories.created_by_key_id` nullable with `ON DELETE SET NULL`.
- Isolated tests on `cairn_test` (with `TRUNCATE ... RESTART IDENTITY CASCADE`) and `cairn_test_migration` for migration cycle testing.
- Verified `vector(768)` and generated `tsvector` columns via `pg_attribute` / `information_schema.columns` in `test_schema.py` to avoid `SAWarning` on `inspect().get_columns()`.

## 5. Differences from the plan

- **Safe `register_vector` guard (`pgvector==0.5.1`, `psycopg==3.3.9`)**: Unconditional `register_vector` on SQLAlchemy `connect` fails before `CREATE EXTENSION vector` exists because `pgvector 0.5.1` raises `psycopg.ProgrammingError`. Guarding on `TypeInfo.fetch(dbapi_conn, "vector") is not None` resolves this cleanly.
- **No other schema differences**: Text columns with `CHECK` constraints, `uuid` `gen_random_uuid()`, `timestamptz`, `Vector(768)`, persisted generated `tsvector`, `BIGSERIAL`, `ON DELETE SET NULL` events, and HNSW/GIN/composite indexes all match Part 4.

## 6. Commands run and results

- `docker compose up -d && docker compose ps` (after `name: cairn` & `127.0.0.1:5432`): `cairn-db-1` `Up (healthy)`, `127.0.0.1:5432->5432/tcp`.
- `cd server && uv run alembic upgrade head && uv run alembic downgrade base && uv run alembic upgrade head` (on `cairn` and `cairn_test`): all succeeded cleanly, ending at `0001 (head)`.
- `cd server && uv run ruff check .`: `All checks passed!` (exit `0`).
- `cd server && uv run ruff format --check .`: `10 files already formatted` (exit `0`).
- `cd server && uv run mypy app migrations tests`: `Success: no issues found in 10 source files` (exit `0`).
- `cd server && uv run pytest -v`: `6 passed in 1.88s` (exit `0`):
  - `test_alembic_upgrade_downgrade_cycle`
  - `test_memories_fact_length_constraint`
  - `test_memories_status_constraint`
  - `test_other_check_constraints`
  - `test_unique_key_hash_and_google_sub`
  - `test_generated_tsvector_vector_roundtrip_and_event_set_null`

## 7. Rules covered

- Schema-level support for **S5** (`memory_events.memory_id` `ON DELETE SET NULL` keeps audit rows without fact content after deleting a memory) is verified in `test_generated_tsvector_vector_roundtrip_and_event_set_null`.
- Trust and security behavioral rules **T1–T11** and **S1–S4** are not yet implemented or tested in Step 1 (policy and pipeline begin in Steps 3–4).

## 8. Open questions

- None.

## 9. Next step

Step 2: Providers

Step 1 complete. Type continue to start Step 2.
