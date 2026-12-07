# Step 0 Report: Scaffold

## 1. Summary

Initialized the Cairn repository on branch `app-build`, configured Docker Compose with a healthy `pgvector/pgvector:pg16` PostgreSQL 16 database, created the Python 3.12 `uv` server skeleton with `pydantic-settings` configuration, startup `EMBED_DIM == 768` enforcement, and `GET /healthz`, and wrote `AGENTS.md` containing Parts 0, 5, 13, 15, and 16 verbatim.

## 2. Files

### Sub-agent 0A (`7849611`)
- Created `.gitignore`
- Created `.env.example`
- Created `docker-compose.yml`
- Created `BUILD_LOG.md`
- Created `DECISIONS.md`

### Sub-agent 0B (`c95e753`)
- Created `server/.python-version`
- Created `server/pyproject.toml`
- Created `server/uv.lock`
- Created `server/app/__init__.py`
- Created `server/app/config.py`
- Created `server/app/main.py`

### Sub-agent 0C (`349b166`)
- Created `AGENTS.md`

### Step 0 Report & Logs (Step Commit)
- Updated `DECISIONS.md`
- Updated `BUILD_LOG.md`
- Created `reports/step-0.md`
- Created `reports/step-0-files.md`
- Created `reports/step-0.diff`

## 3. Libraries checked

- `fastapi==0.165.0`: Checked `FastAPI.__init__` (`title`, `lifespan`), `@application.get`, and `fastapi.testclient.TestClient` lifespan execution on `__enter__`.
- `pydantic==2.14.4`: Checked `Field(min_length=32)` and compatibility of `pydantic.mypy` plugin with `mypy==2.4.1` under `strict = true`.
- `pydantic-settings==2.16.3`: Checked `BaseSettings` and `SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore")`.
- `uvicorn==0.55.0`: Checked `uvicorn app.main:app` startup and `lifespan` execution.
- `mcp==2.3.0`: Inspected `mcp.server` exports (`MCPServer`, `Server`, `streamable_http`, `streamable_http_manager`, `sse`, `stdio`) ahead of Step 6.
- `sqlalchemy==2.1.9`: Verified `sqlalchemy.create_engine`; noted that `sqlalchemy` without `[asyncio]` does not install `greenlet` (sync sessions work as planned).
- `pgvector==0.5.1`: Verified `pgvector.sqlalchemy.Vector.__init__(self, dim: int | None = None) -> None`.
- `authlib==1.9.10`: Verified `authlib.integrations.starlette_client.OAuth` import availability.
- `httpx==0.29.0`, `respx==0.23.1`, `alembic==1.20.1`, `itsdangerous==2.2.0`, `jinja2==3.1.6`, `psycopg==3.3.9`, `pytest==9.2.0`, `ruff==0.17.6`, `mypy==2.4.1`: Verified installed versions in `server/.venv` (Python `3.12.16`).

## 4. Decisions

All recorded in `DECISIONS.md`:
- Compose `db` service uses `pgvector/pgvector:pg16` on port `5432`, credentials/db `cairn`, named volume `pgdata`.
- Server `uv` project and `uv.lock` live in `server/` with PEP 735 `[dependency-groups] dev`.
- Added `pydantic-settings` (`2.16.3`) for environment loading per Part 3; `create_app()` loads `get_settings()` so missing/short `SESSION_SECRET` fails immediately, while `lifespan` validates `EMBED_DIM == 768`.
- Selected `uvicorn[standard]` (`0.55.0`) for `uvloop`/`httptools` support.
- Installed sync `sqlalchemy>=2.0` (`2.1.9`) without `[asyncio]` (`greenlet` not needed for sync handlers/sessions).
- Documented that blank `GOOGLE_CLIENT_ID=` / `GOOGLE_CLIENT_SECRET=` in `.env.example` parse as `""`, so Step 8 OAuth readiness checks must check truthiness (`bool(id and secret)`).

## 5. Differences from the plan

- **MCP package version (`mcp==2.3.0`)**: Part 2/Part 8 mentions `FastMCP` and `streamable_http_app()`. In installed `mcp==2.3.0`, `mcp.server` exports `MCPServer`, `Server`, `streamable_http`, and `streamable_http_manager`. Step 6 will verify the exact `mcp==2.3.0` server class and ASGI mounting API from source before writing MCP code, and log the concrete API difference in `DECISIONS.md`.

## 6. Commands run and results

- `docker compose config`: exited `0`, validated Compose service `db`.
- `newgrp docker` + `docker compose up -d`: pulled `pgvector/pgvector:pg16`, started `codeverse20project-db-1`.
- `docker compose ps` & `docker compose exec -T db pg_isready -U cairn -d cairn`: container `Up (healthy)`, `/var/run/postgresql:5432 - accepting connections`.
- `docker compose exec -T db psql -U cairn -d cairn -c "SELECT name, default_version FROM pg_available_extensions WHERE name = 'vector';"`: returned `vector | 0.8.7`.
- `cd server && uv run ruff check .`: `All checks passed!` (exit `0`).
- `cd server && uv run ruff format --check .`: `3 files already formatted` (exit `0`).
- `cd server && uv run mypy app`: `Success: no issues found in 3 source files` (exit `0`).
- `cd server && uv run pytest`: `collected 0 items` (exit `5` — no test files exist in Step 0; tests begin in Step 1).
- `TestClient(app)` `GET /healthz` with valid `SESSION_SECRET`: `200 {'status': 'ok'}`.
- Live `uvicorn app.main:app --host 127.0.0.1 --port 18787` + `curl -sf http://127.0.0.1:18787/healthz`: returned `{"status":"ok"}`.
- Startup without `SESSION_SECRET`: exited `1` with Pydantic `ValidationError`.
- Startup with `EMBED_DIM=512`: raised `RuntimeError: EMBED_DIM must be 768 to match database vector(768) schema; got 512.`

## 7. Rules covered

- None yet (no behavioral tests in Step 0; T1–T11 and S1–S5 begin in Step 3 / Step 4).

## 8. Open questions

- None for Step 0. (Note: the user's current IDE session needs to be restarted or use `newgrp docker` when running `docker` CLI commands if supplementary groups haven't refreshed in the parent process; `docker.service` and `docker.socket` are active and TCP `localhost:5432` is accessible directly.)

## 9. Next step

Step 1: Database

Step 0 complete. Type continue to start Step 1.
