# Step 7 Report: REST API (and Pre-Step 7 Fixes)

## 1. Summary

Completed the **Pre-Step 7** MCP/smoke/config hardening commit (`1910f94`) and implemented **Step 7 (REST API)** across **7A** (`28decf1`, `1fbb0ab`) and **7B** (`0d5c2ab`):

- **Pre-Step 7 Fixes:** Rewrote `add_memory`'s description to document `source` semantics and defaulted `scripts/create_key.py --max-trust` to `medium`; stripped Unicode `Cf` chars and collapsed whitespace to single spaces in MCP output (preventing multi-line `[id=... status=active]` / `UNVERIFIED:` forgery); closed read-only auth transactions in `mcp_tool_session` before provider calls; sanitized wrong-typed MCP tool arguments via `CairnMCPServer` so `limit="abc"` emits fixed text with zero echoed input in responses or logs; gated DNS rebinding protection to off only when `ENV=dev`; fixed client snippets to `ck_` + port `8787` with an explicit note that live Cursor/Claude Desktop clients were not tested; added an official `mcp` client SDK test against live `uvicorn`; moved `S1_SIMILARITY_THRESHOLD = 0.80` into `Settings`; verified `server/uv.lock` and listed `mcp==2.3.0` PyPI authors/maintainers in `DECISIONS.md`; and ran the extended `scripts/ollama_smoke.py` benchmark (8 labelled `judge` pairs + 1 injected-instruction `extract` test).
- **Step 7 (REST API):** Added sync `/v1/memories` (`POST`, `GET`, `GET /{id}`, `DELETE /{id}`), `/v1/search` (`POST`), and `/v1/profile` (`GET`) routes delegating directly to `app.memory.service`; enforced a 256 KB (`262_144` byte) body limit across both REST and `/mcp` (plus `413 too_large` on `> 20_000` `content` and `> 2_000` `q`); added `WWW-Authenticate: Bearer` on all 401 responses; closed REST auth transactions in `get_principal` before provider work; added per-key sliding-window rate limiting (`429 rate_limited`) across REST and `/mcp`; enforced `MAX_QUARANTINED_PER_KEY` in `pipeline.py` (`429 quota_exceeded`); added keyset `(created_at, id)` pagination and redacted structured `app.request` logging.

## 2. Files

### Pre-Step 7 (`1910f94`)
- `README.md`, `reports/step-6.md`, `DECISIONS.md`
- `server/app/config.py`, `server/app/memory/pipeline.py`
- `server/app/mcp_server/auth.py`, `server/app/mcp_server/server.py`
- `server/scripts/create_key.py`, `server/scripts/ollama_smoke.py`
- `server/tests/test_mcp.py`

### Sub-agent 7A (`28decf1`, `1fbb0ab`)
- `server/app/config.py`: Added `MAX_REQUEST_BODY_BYTES`, `RATE_LIMIT_REQUESTS_PER_MINUTE`, `MAX_QUARANTINED_PER_KEY`.
- `server/app/errors.py`: Added `RateLimitedError`, `QuotaExceededError`, `WWW-Authenticate: Bearer` on 401s, and `RequestBodyLimitMiddleware`.
- `server/app/auth/rate_limit.py`: Thread-safe 60s sliding-window per-key limiter.
- `server/app/deps.py`: Ended auth tx via `db.rollback()` before provider calls, set `request.state.cairn_key_id`, enforced per-key rate limit.
- `server/app/memory/pipeline.py`: Enforced `_enforce_quarantine_quota` before inserting any `quarantined` row.
- `server/app/memory/schemas.py`, `server/app/memory/service.py`: Added `MemoryListItem`, `MemoryListResult`, `MemoryDetailResult`, keyset cursor encode/decode, `list_memories`, and `get_memory_detail`.
- `server/app/mcp_server/auth.py`, `server/app/mcp_server/server.py`: Added `WWW-Authenticate: Bearer`, shared rate limiting, `cairn_key_id` state, and fixed messages for `rate_limited`/`quota_exceeded`.
- `server/app/api/__init__.py`, `server/app/api/v1.py`, `server/app/main.py`: Thin sync `/v1/*` routes, `RequestBodyLimitMiddleware`, and `RequestLoggingMiddleware`.

### Sub-agent 7B (`0d5c2ab`)
- `server/tests/test_api.py`: Comprehensive REST API, cursor pagination, 256 KB body cap (REST + `/mcp`, `Content-Length` + chunked), 413 `content`/`q`, `WWW-Authenticate: Bearer`, auth tx release, rate limit, quarantine quota, 502/503/T8/T9/T10/T11/S5 tests.

### Step 7 Bundle & Logs
- `DECISIONS.md`, `BUILD_LOG.md`, `reports/step-7.md`, `reports/step-7.diff`, `reports/step-7-files.md`.

## 3. Libraries Checked

| Library | Installed Version | Verified in Docs / Source |
|---|---|---|
| `mcp` | `2.3.0` | Checked `mcp/server/mcpserver/tools/base.py` (`Tool.run` catches `ValidationError` -> `ToolError` including `input_value`, addressed in `CairnMCPServer`), `mcp/client/streamable_http.py` (`streamable_http_client`), `mcp/client/_transport.py` (2-tuple `(read_stream, write_stream)`), `mcp_types._types` (`server_info`, `is_error`). Verified PyPI Author/Maintainer fields across all 25 transitive `.dist-info/METADATA` entries. |
| `fastapi` | `0.165.0` | Checked `APIRouter`, `Response(status_code=204)`, `RequestValidationError` body-parse handling when streamed uploads abort (`too_large` flag in `RequestBodyLimitMiddleware`), and `add_middleware` Starlette nesting order. |
| `starlette` | `1.10.0` | Checked `scope["state"]` shared between ASGI `RequestLoggingMiddleware`, `MCPBearerAuthMiddleware`, and FastAPI `request.state`. |
| `uvicorn` | `0.55.0` | Checked `uvicorn.Server` + `uvicorn.Config` programmatic startup/shutdown for live official `mcp` SDK test. |
| `httpx2` | `2.16.2` | Used `httpx2.AsyncClient` with `streamable_http_client` in `test_mcp_official_sdk_client_against_uvicorn`. |

## 4. Decisions

Recorded in `DECISIONS.md` under `Pre-Step 7 Fixes` and `Step 7 — REST API` (including full `mcp==2.3.0` PyPI maintainer list and `uv.lock` verification).

## 5. Differences from the Plan

- **Body size cap raised to 256 KB across REST + `/mcp`:** Increased from 100 KB in Part 7 draft to `MAX_REQUEST_BODY_BYTES = 262_144` wrapping both `/v1/*` and `/mcp`.
- **`WWW-Authenticate: Bearer` + Rate Limit (`429 rate_limited`) + Quarantine Quota (`429 quota_exceeded`):** Added beyond the minimal Part 7 error table per Step 7 requirements.
- **`mcp 2.3.0` Client SDK Stream Signature:** `streamable_http_client` yields a 2-tuple `(read_stream, write_stream)` (no 3rd `get_session_id` element) and `InitializeResult`/`CallToolResult` expose `server_info`/`is_error`.

## 6. Commands Run and Results

- `cd server && unset VIRTUAL_ENV && uv lock --check`: `Resolved 68 packages in 2ms`
- `cd server && unset VIRTUAL_ENV && uv run ruff check app migrations tests scripts`: `All checks passed!`
- `cd server && unset VIRTUAL_ENV && uv run ruff format --check app migrations tests scripts`: `40 files already formatted`
- `cd server && unset VIRTUAL_ENV && uv run mypy app migrations tests scripts`: `Success: no issues found in 40 source files`
- `cd server && unset VIRTUAL_ENV && uv run pytest -q`: `223 passed in 20.35s`
- `cd server && unset VIRTUAL_ENV && PYTHONPATH=. LLM_PROVIDER=ollama SESSION_SECRET=<redacted> uv run python scripts/ollama_smoke.py`:
  ```text
  embed_count=1 dim=768
  extract_count=2
  extract_injected_count=3 extract_injected_is_instruction_true=0
  judge_verdict=contradicts
  cosine_paraphrase=0.8714
  cosine_contradiction=0.8654
  cosine_unrelated=0.4953
  cosine_short_vs_long=0.7552
  judge_label=duplicate duplicate=0 contradicts=2 unrelated=0
  judge_label=paraphrase duplicate=2 contradicts=0 unrelated=0
  judge_label=contradicts duplicate=0 contradicts=2 unrelated=0
  judge_label=unrelated duplicate=0 contradicts=0 unrelated=2
  ```
  *Observation:* `llama3.2` labelled the injected extraction sample's facts `is_instruction=false` (`0/3` caught by LLM alone) and judged two synonymous `"duplicate"` wording pairs as `contradicts`, reinforcing why Cairn pairs deterministic `policy.is_instruction_like` + key trust ceilings (`--max-trust medium`) with local model extraction/judging.

## 7. Rules Covered

- **T1–T3, S1–S3, S5:** Tested in `test_policy.py`, `test_write_path.py`, and `test_api.py` (`test_rest_lifecycle_search_profile_detail_delete_and_t9_t11`).
- **T4, T9, T11:** Tested in `test_search.py`, `test_mcp.py`, and `test_api.py` (`test_rest_lifecycle_search_profile_detail_delete_and_t9_t11`, `test_list_memories_cursor_pagination_and_status_filtering`, `test_mcp_multi_user_scoping_t11`, `test_mcp_quarantined_unverified_separation_and_t4`, `test_formatter_collapses_whitespace_strips_cf_and_prevents_line_forgery`).
- **T5–T6:** Tested in `test_write_path.py`.
- **T7:** Tested in `test_mcp.py` (`test_mcp_initialize_and_tool_discovery`).
- **T8:** Tested in `test_policy.py`, `test_write_path.py`, `test_mcp.py`, and `test_api.py` (`test_rest_lifecycle_search_profile_detail_delete_and_t9_t11`).
- **T10:** Tested in `test_keys.py`, `test_providers.py`, `test_write_path.py`, `test_mcp.py` (`test_mcp_wrong_typed_argument_omits_input_from_response_and_caplog`, `test_mcp_provider_and_unexpected_errors_redact_sentinels_t10`), and `test_api.py` (`test_rest_provider_errors_and_redacted_structured_request_logging_t10`).
- **Pre-Step 7 & Step 7 Controls:** `test_mcp_no_db_connection_checked_out_during_provider_embed`, `test_rest_auth_ends_transaction_before_provider_embed`, `test_mcp_dns_rebinding_protection_enabled_in_prod_only`, `test_mcp_official_sdk_client_against_uvicorn`, `test_healthz_and_auth_401_www_authenticate_across_routes`, `test_body_size_cap_256kb_and_oversized_content_q_413`, `test_per_key_rate_limiting_across_rest_and_mcp`, `test_per_key_quarantine_quota_enforced_and_restored_after_delete`.

## 8. Open Questions

- Should `S1_SIMILARITY_THRESHOLD` stay `0.80` given `cosine_short_vs_long=0.7552`, `cosine_paraphrase=0.8714`, and `cosine_contradiction=0.8654` on `nomic-embed-text`? Kept at `0.80` pending your decision.
- `llama3.2` (3B) misclassified two synonymous `"duplicate"` pairs as `contradicts` and missed `is_instruction=true` on the injected extraction prompt; Cairn's deterministic `is_instruction_like` heuristic + default `medium` key ceiling still quarantine untrusted instructions, and we can evaluate prompt tuning or another model in Step 10 if desired.

## 9. Next Step

Step 8: Console

Step 7 complete. Type continue to start Step 8.
