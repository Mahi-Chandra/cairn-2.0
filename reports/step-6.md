# Step 6 Report: MCP Server (and Pre-Step 6 Fixes)

## 1. Summary

Completed the **Pre-Step 6** database/search/provider hardening commit (`1337731`) and implemented **Step 6 (MCP Server)** across sub-agents **6A** (`6f8d1a1`) and **6B** (`a982b9d`):

- **Pre-Step 6 Fixes:** Fixed `vector_stmt` ordering in `app/memory/search.py` to single-column `embedding <=> query_vec` so PostgreSQL selects `ix_memories_embedding_hnsw` (verified via `EXPLAIN` and `test_search_multi_user_hnsw_iterative_scan_finds_all_user_matches` after dropping `ix_memories_user_container_status` inside the test transaction); added `MAX_QUERY_CHARS = 2000` (`413 too_large`) in both `SearchRequest` and `search_memories`; added `verify_pgvector_version` (>= `0.8.0`) in `lifespan` plus `README.md`; encapsulated nomic-embed-text task prefixing inside `OllamaProvider.embed(..., task=...)` without the `startswith` skip; added `is_instruction` to `ProfileMemoryItem`; and extended `scripts/ollama_smoke.py` with labelled synthetic cosine pairs (`paraphrase`, `contradiction`, `unrelated`, `short_vs_long`), run live against local Ollama (`nomic-embed-text` + `llama3.2`).
- **Step 6 (MCP Server):** Mounted a stateless JSON Streamable HTTP MCP server (`mcp==2.3.0` `MCPServer`) at `/mcp` on FastAPI, gated by `MCPBearerAuthMiddleware` (HTTP `401` JSON before MCP execution), exposing `add_memory`, `search_memories` (without `include_unverified`), `get_profile`, and `forget_memory` (no approve/reject tool). Tool outputs start with the T9 header, wrap facts in `<memories_data>`, isolate quarantined items into a separate `UNVERIFIED:` / `<unverified_data>` block showing count-only for instruction-like items, and map all failures to fixed error messages only.

## 2. Files

### Pre-Step 6 (`1337731`)
- `README.md` (created): Documents PostgreSQL 16 + `pgvector >= 0.8.0` startup requirement.
- `DECISIONS.md` (modified): Logged all 6 Pre-Step 6 decisions.
- `server/app/db.py` (modified): Added `MIN_PGVECTOR_VERSION`, `parse_pgvector_version`, and `verify_pgvector_version`.
- `server/app/main.py` (modified): Called `verify_pgvector_version(get_engine())` in `lifespan`.
- `server/app/providers/base.py` (modified): Added `EmbedTask` and `task: EmbedTask | None = None` on `LLMProvider.embed`.
- `server/app/providers/fake.py` (modified): Added unused `*, task: EmbedTask | None = None` on `FakeProvider.embed`.
- `server/app/providers/ollama.py` (modified): Moved `prepare_embed_texts` here (always prepends prefix when `task` is set and `"nomic-embed-text" in embed_model`) and added `*, task: EmbedTask | None = None` on `OllamaProvider.embed`.
- `server/app/memory/schemas.py` (modified): Added `MAX_QUERY_CHARS = 2_000`, `SearchRequest` length check raising `TooLargeError`, and `ProfileMemoryItem.is_instruction`.
- `server/app/memory/search.py` (modified): Removed `OllamaProvider` check/`prepare_embed_texts`, enforced `MAX_QUERY_CHARS`, called `provider.embed([q], task="search_query")`, and dropped `, Memory.id.asc()` from `vector_stmt.order_by(...)`.
- `server/app/memory/pipeline.py` (modified): Replaced `prepare_embed_texts` call with `provider.embed(..., task="search_document")`.
- `server/app/memory/service.py` (modified): Populated `is_instruction=row.is_instruction` in `_to_profile_item`.
- `server/scripts/ollama_smoke.py` (modified): Added synthetic pair cosine benchmarks (`paraphrase`, `contradiction`, `unrelated`, `short_vs_long`) using `task="search_document"`.
- `server/tests/test_providers.py`, `server/tests/test_search.py`, `server/tests/test_write_path.py` (modified): Updated provider `embed` signatures and added tests for HNSW `EXPLAIN` proof, `MAX_QUERY_CHARS`, `ProfileMemoryItem.is_instruction`, always-prepend nomic prefixing, and `verify_pgvector_version`.

### Sub-agent 6A Server (`6f8d1a1`)
- `server/app/mcp_server/__init__.py` (created): Package exports.
- `server/app/mcp_server/auth.py` (created): `resolve_authorization_header`, `mcp_tool_session`, `authenticate_mcp_headers`, and `MCPBearerAuthMiddleware`.
- `server/app/mcp_server/server.py` (created): `MEMORY_DATA_HEADER`, `_FIXED_ERROR_MESSAGES`, XML `<` neutralization, separated `UNVERIFIED` formatting, `create_mcp_server()`, and `create_mcp_http_app()`.
- `server/scripts/create_key.py` (created): Dev-only CLI (`seed_dev_api_key`, `main`) printing a newly created API key once.
- `server/app/main.py` (modified): Mounted `/mcp` via `MCPBearerAuthMiddleware` and ran `mcp_server.session_manager.run()` inside `lifespan`.

### Sub-agent 6B Tests (`a982b9d`)
- `server/tests/test_mcp.py` (created): End-to-end HTTP `/mcp` and unit formatter tests (401 auth boundary, tool discovery & schema checks, lifecycle & T9 wrapping, T11 scoping, quarantined `UNVERIFIED` / instruction-only count suppression, T4 exclusion, T8 trust ceiling, fixed error text & T10 redaction).

### Step 6 Bundle & Logs
- `DECISIONS.md` (modified), `BUILD_LOG.md` (modified), `reports/step-6.md`, `reports/step-6.diff`, `reports/step-6-files.md`.

## 3. Libraries Checked

| Library | Installed Version | Verified in Docs / Source |
|---|---|---|
| `mcp` | `2.3.0` | Inspected `mcp/server/fastmcp.py` (`FastMCP` renamed to `MCPServer`), `mcp/server/mcpserver/server.py`, `mcp/server/lowlevel/server.py` (`streamable_http_app`, default localhost `TransportSecuritySettings`), `mcp/server/streamable_http_manager.py` (`StreamableHTTPSessionManager` single-use `.run()`, `stateless=True`, `json_response=True`), `mcp/server/mcpserver/tools/base.py` (`ToolError`, `structured_output`), `mcp/server/mcpserver/utilities/func_metadata.py` (sync functions run via `anyio.to_thread.run_sync`), `mcp/server/mcpserver/utilities/context_injection.py` (bare `Context` required). |
| `starlette` | `1.10.0` | Checked `starlette.routing.Route`, `starlette.responses.JSONResponse`, and `starlette.types` (`ASGIApp`, `Receive`, `Scope`, `Send`). |
| `fastapi` | `0.165.0` | Verified `@field_validator` raising `TooLargeError` propagates directly to `CairnError` handler (HTTP 413), router `Route("/mcp", ...)` preserves FastAPI 404 JSON on unmatched routes. |
| `anyio` | `4.16.0` | Verified `anyio.to_thread.run_sync` for running sync SQLAlchemy auth lookup from async ASGI middleware. |
| `pgvector` (Postgres ext / Python) | `0.8.7` (ext) / `0.5.1` (py) | Verified `SELECT extversion FROM pg_extension WHERE extname = 'vector'` (`0.8.7`) and `EXPLAIN` HNSW index scan behavior with single-column distance `ORDER BY`. |

### `mcp==2.3.0` Dependency Tree & Package Justifications

```text
mcp v2.3.0
├── anyio v4.16.0               (async concurrency primitives and anyio.to_thread worker execution for sync tools)
│   ├── idna v3.20              (internationalized domain parsing for URLs)
│   └── typing-extensions v4.16.0
├── httpx2 v2.16.2              (async/sync HTTP client bundled by mcp 2.3.0 client/transport internals & Starlette TestClient)
│   ├── httpcore2 v2.16.2       (low-level HTTP/1.1 & HTTP/2 connection pooling for httpx2)
│   │   ├── h11 v0.16.0         (pure-Python HTTP/1.1 protocol state machine)
│   │   └── truststore v0.10.5  (OS native CA trust store integration for TLS)
│   ├── idna v3.20
│   ├── truststore v0.10.5
│   └── typing-extensions v4.16.0
├── jsonschema v4.26.0          (JSON Schema validation of tool definitions & arguments)
│   ├── attrs v26.1.0           (class boilerplate required by jsonschema & referencing)
│   ├── jsonschema-specifications v2025.9.1 (bundled JSON Schema meta-schema definitions)
│   │   └── referencing v0.37.0 (JSON Schema `$ref` resolution)
│   │       ├── attrs v26.1.0
│   │       ├── rpds-py v2026.9.1 (immutable persistent data structures for referencing)
│   │       └── typing-extensions v4.16.0
│   ├── referencing v0.37.0 (*)
│   └── rpds-py v2026.9.1
├── mcp-types v2.3.0            (Pydantic models & protocol constants for MCP JSON-RPC messages)
│   ├── pydantic v2.14.4
│   │   ├── annotated-types v0.8.0
│   │   ├── pydantic-core v2.50.5
│   │   │   └── typing-extensions v4.16.0
│   │   ├── typing-extensions v4.16.0
│   │   └── typing-inspection v0.4.5
│   └── typing-extensions v4.16.0
├── opentelemetry-api v1.45.2   (optional OpenTelemetry span hooks in mcp.server._otel)
│   └── typing-extensions v4.16.0
├── pydantic v2.14.4 (*)        (model validation & schema generation)
├── pyjwt v2.15.1               (JWT handling in mcp.server.auth OAuth/RS helpers)
├── python-multipart v0.0.34    (form parsing for mcp.server.auth endpoints)
├── sse-starlette v3.7.1        (SSE streaming response helper imported by Streamable HTTP transport)
│   ├── anyio v4.16.0 (*)
│   └── starlette v1.10.0
├── starlette v1.10.0 (*)       (ASGI routing/request/response layer for streamable_http_app)
├── typing-extensions v4.16.0   (backported typing constructs)
├── typing-inspection v0.4.5 (*) (runtime inspection of annotated/generic tool parameters)
└── uvicorn v0.55.0             (ASGI HTTP server CLI/runner for standalone MCP servers)
    ├── click v8.5.1
    └── h11 v0.16.0
```

## 4. Client Config Snippets

Start the Cairn server locally (`uvicorn app.main:app --host 127.0.0.1 --port 8787`) and mint a dev key with `cd server && uv run python -m scripts.create_key --email you@example.com`. Neither the Cursor nor the Claude Desktop snippet was tested against live Cursor or Claude Desktop apps; only the official Python `mcp` SDK client against `uvicorn` was tested.

### Cursor (`.cursor/mcp.json` or `~/.cursor/mcp.json`, not tested in live Cursor)

```json
{
  "mcpServers": {
    "cairn": {
      "url": "http://127.0.0.1:8787/mcp",
      "headers": {
        "Authorization": "Bearer ck_your_api_key_here"
      }
    }
  }
}
```

### Claude Desktop (`claude_desktop_config.json`, `mcp-remote` pattern, not tested in live Claude Desktop)

```json
{
  "mcpServers": {
    "cairn": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-remote",
        "http://127.0.0.1:8787/mcp",
        "--header",
        "Authorization:${AUTH_HEADER}"
      ],
      "env": {
        "AUTH_HEADER": "Bearer ck_your_api_key_here"
      }
    }
  }
}
```

## 5. Decisions & Differences from the Plan

All logged in `DECISIONS.md`:
- **Pre-Step 6 Fixes:** Single-column HNSW `ORDER BY` for planner index use (`Memory.id` tie-breaking in Python); `MAX_QUERY_CHARS = 2_000` enforced in `SearchRequest` & `search_memories`; startup `pgvector >= 0.8.0` check + `README.md`; provider-encapsulated `task` prefixes in `OllamaProvider.embed` without `startswith` skip; `ProfileMemoryItem.is_instruction`; synthetic cosine pairs in `scripts/ollama_smoke.py`.
- **`mcp==2.3.0` (`MCPServer`) vs `1.x`:** `FastMCP` was renamed to `MCPServer` in `mcp==2.3.0`; verified it natively supports stateless JSON Streamable HTTP (`streamable_http_app(streamable_http_path="/mcp", json_response=True, stateless_http=True)`), so `mcp==2.3.0` is retained.
- **Per-App `MCPServer`, Transport Security, & Lifespan:** `create_app()` constructs a fresh `MCPServer` per app (since `session_manager.run()` is single-use), disables localhost-only DNS rebinding rejection (`enable_dns_rebinding_protection=False`) because Bearer key auth protects `/mcp` and `TestClient` uses `Host: testserver`, mounts `/mcp` via `MCPBearerAuthMiddleware` directly on FastAPI's router, and runs `mcp_server.session_manager.run()` in `lifespan`.
- **Plan Overrides (Security Tightening):** Removed `include_unverified` parameter from MCP `search_memories` (`include_unverified=False` always, Rule T4); wrapped results inside `<memories_data>` with `<` escaping; isolated quarantined items into a separate `UNVERIFIED:` / `<unverified_data>` block omitting instruction-like text completely (count only); enforced compile-time fixed error strings in `ToolError` without forwarding dynamic exception text; and set `structured_output=False`.

## 6. Commands Run and Results

- `cd server && unset VIRTUAL_ENV && uv run ruff check app migrations tests scripts`: `All checks passed!`
- `cd server && unset VIRTUAL_ENV && uv run ruff format --check app migrations tests scripts`: `36 files already formatted`
- `cd server && unset VIRTUAL_ENV && uv run mypy app migrations tests scripts`: `Success: no issues found in 36 source files`
- `cd server && unset VIRTUAL_ENV && uv run pytest -q`: `210 passed in 11.28s`
- `cd server && unset VIRTUAL_ENV && PYTHONPATH=. LLM_PROVIDER=ollama SESSION_SECRET=<redacted> uv run python scripts/ollama_smoke.py`:
  ```text
  embed_count=1 dim=768
  extract_count=2
  judge_verdict=contradicts
  cosine_paraphrase=0.8714
  cosine_contradiction=0.8654
  cosine_unrelated=0.4953
  cosine_short_vs_long=0.7552
  ```

## 7. Rules Covered

- **T1–T3, S1–S3, S5:** Tested across `test_policy.py` and `test_write_path.py` (including `test_add_source_capped_by_key_ceiling_t1`, `test_add_eligibility_medium_high_and_instruction_t2_t3`, `test_supersession_similarity_boundary_080_included_079_excluded_s1`, `test_contradiction_supersedes_equal_or_higher_and_quarantines_lower_s3`, `test_forget_memory_ceiling_cross_user_and_events_preserved_t8_t11_s5`).
- **T4:** Tested in `test_search.py` (`test_search_excludes_quarantined_by_default_and_labels_unverified_t4_t9`, `test_profile_static_dynamic_limits_and_30_day_window_t4`) and `test_mcp.py` (`test_mcp_quarantined_unverified_separation_and_t4`, `test_mcp_initialize_and_tool_discovery` verifying `include_unverified` is not exposed).
- **T5–T6:** Tested in `test_write_path.py` (`test_quarantined_fact_skips_supersession_and_corroboration_t5`, `test_duplicate_corroborates_without_raising_trust_t6_s2`).
- **T7:** Tested in `test_mcp.py` (`test_mcp_initialize_and_tool_discovery` asserts no `approve` or `reject` tool exists in `tools/list`).
- **T8:** Tested in `test_policy.py`, `test_write_path.py`, and `test_mcp.py` (`test_mcp_forget_enforces_key_trust_ceiling_t8`).
- **T9:** Tested in `test_search.py` and `test_mcp.py` (`test_mcp_e2e_lifecycle_and_t9_wrapping`, `test_formatters_separate_unverified_and_hide_instruction_text`).
- **T10:** Tested in `test_keys.py`, `test_providers.py`, `test_write_path.py`, and `test_mcp.py` (`test_mcp_auth_boundary_returns_uniform_401_and_redacts_secrets`, `test_mcp_validation_errors_use_fixed_messages_only`, `test_mcp_provider_and_unexpected_errors_redact_sentinels_t10`).
- **T11:** Tested in `test_write_path.py`, `test_search.py`, and `test_mcp.py` (`test_mcp_multi_user_scoping_t11`).

## 8. Open Questions

- None blocking Step 7. Note: `scripts/ollama_smoke.py` confirmed real `nomic-embed-text` cosine for `short_vs_long` was `0.7552` (below `0.80`), while `paraphrase` (`0.8714`) and `contradiction` (`0.8654`) both cleared `0.80`, and `unrelated` was `0.4953`.

## 9. Next Step

Step 7: REST API

Step 6 complete. Type continue to start Step 7.
