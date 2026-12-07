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

## Step 6 — MCP Server
- **Date:** 2026-11-28
- **Branch:** `app-build`
- **Sub-agents:** 6A (Server), 6B (Tests)
- **Built:** Pre-Step 6 fixes (single-column HNSW ordering for planner compliance + `EXPLAIN` proof, `MAX_QUERY_CHARS=2000` 413 check, startup `pgvector >= 0.8.0` check + `README.md`, `LLMProvider.embed(..., task=...)` encapsulation without `startswith` skip, `ProfileMemoryItem.is_instruction`, synthetic cosine pairs in `scripts/ollama_smoke.py`), Streamable HTTP JSON MCP server using `mcp==2.3.0` `MCPServer` mounted at `/mcp` (`app/mcp_server/server.py`, `app/mcp_server/auth.py`, `app/main.py`) with `MCPBearerAuthMiddleware` (401 before tool dispatch), four tools (`add_memory`, `search_memories` without `include_unverified`, `get_profile`, `forget_memory`), `<memories_data>` / separate `<unverified_data>` (count-only for instruction-like quarantined facts), fixed `ToolError` strings, dev-only `scripts/create_key.py`, and MCP HTTP/security tests (`tests/test_mcp.py`).
- **Verified:** `ruff check`, `ruff format --check`, `mypy app migrations tests scripts`, `pytest -q` (`210 passed`), and live `scripts/ollama_smoke.py` against local `ollama` (`nomic-embed-text` + `llama3.2`).

## Step 7 — REST API
- **Date:** 2026-11-28
- **Branch:** `app-build`
- **Sub-agents:** Pre-Step 7 Fixes (`1910f94`), 7A (`28decf1`, `1fbb0ab`), 7B (`0d5c2ab`)
- **Built:** Pre-Step 7 MCP hardening (`source` tool description, `--max-trust medium` default, single-line/`Cf` escaping, auth tx release, sanitized ValidationError in `CairnMCPServer`, `ENV`-gated DNS rebinding protection, `README.md`/`step-6.md` `ck_` + port `8787` snippet fixes, `S1_SIMILARITY_THRESHOLD` config, live `uvicorn` + official `mcp` SDK client test, extended 8-pair judge + injected extract smoke check, `mcp` PyPI maintainers in `DECISIONS.md`), REST `/v1/*` routes (`app/api/v1.py`) on shared `memory.service`, 256 KB ASGI body limit (`RequestBodyLimitMiddleware`) covering REST + `/mcp`, `WWW-Authenticate: Bearer` on all 401s, per-key sliding-window rate limiter (`app/auth/rate_limit.py`), per-key quarantined-fact quota (`MAX_QUARANTINED_PER_KEY`), REST auth tx release (`app/deps.py`), cursor-paginated `list_memories` & `get_memory_detail`, redacted structured `app.request` logging (`app/main.py`), and REST API test suite (`tests/test_api.py`).
- **Verified:** `ruff check`, `ruff format --check`, `mypy app migrations tests scripts`, `pytest -q` (`223 passed`), and live `scripts/ollama_smoke.py` (8 judge pairs + injected extract) against `nomic-embed-text` + `llama3.2`.

## Step 8 — Console
- **Date:** 2026-11-29
- **Branch:** `app-build`
- **Sub-agents:** Pre-Step 8 Fixes (`07431f6`), 8A (`aa3fdf6`, `802fddc`), 8B (`90e78fe`, `91046f4`), 8C (`38ba3f2`)
- **Built:** Pre-Step 8 hardening (graceful over-quota quarantine drop `AddCounts.quarantine_dropped`, `MAX_JUDGE_CALLS_PER_ADD=25` + `lock_timeout='5s'` / `idle_in_transaction_session_timeout='60s'`, `assistant` key read restrictions + `403 forbidden_by_trust`, `Retry-After: 60` on 429s, MCP `(`/`)` bracket sanitization, `BASE_URL`-derived prod hosts, `mcp-remote` snippet, extended `scripts/ollama_smoke.py`), Google OAuth login/callback with `state`+`nonce` & session/CSRF rotation (`app/auth/google.py`, `app/auth/session.py`), signed `cairn_session` cookie middleware (`app/main.py`), dependency-free autoescaped Jinja2 console (`app/console/routes.py`, `templates/*.html`, `static/style.css`) with strict CSP headers, API key create/revoke/bulk-reject, S4 human review approve/reject + memory browse/forget (`app/memory/service.py`, `app/memory/pipeline.py`), and offline OIDC/console test suite (`tests/test_console.py`).
- **Verified:** `ruff check`, `ruff format --check`, `mypy app migrations tests scripts` (`45 source files`), `pytest -q` (`230 passed`), live `llama3.2` `ollama_smoke.py`, and live `llama3.2` 20-fact `add_memories` timing (`90.22s` with `timeout=240s`, `ReadTimeout` at default `60s`; 7–8B `ollama_smoke.py` not verified due to host download speed/free RAM).

## Step 10 — Eval, Docs & Final Audit (Step 9 SDK Skipped)
- **Date:** 2026-11-29
- **Branch:** `app-build`
- **Sub-agents:** Pre-Step 10 Fixes (`30c21ae`), 10A (`a0e9c85`), 10B (`2ebb375`), 10C (`057435e`)
- **Built:** Pre-Step 10 hardening (fail-closed judge budget `reason="judge_skipped"`, chunk-level tainting `tainted_by_chunk`, third-person heuristic phrases & whole-word `INSTRUCTION_STARTS_WITH`, `raw_input_heuristic_true` in `scripts/ollama_smoke.py`, review page key name + read-only similar active candidates + instruction-like warning + console-only `POST /memories/{id}/restore`, 12h `SESSION_MAX_AGE_SECONDS`, `populate_existing=True` under lock + 2-thread concurrent approve test, `LLM_TIMEOUT_SECONDS=120.0`, `urlencode` pagination links, and `DECISIONS.md` / `step-8.md` accuracy fixes), scripted Fake+Ollama evaluation & local HTML attack demo (`eval/cases.json`, `eval/run_eval.py`, `eval/demo/poisoned_page.html`, `eval/demo/run_demo.py`, `reports/eval.md`), complete documentation (`README.md`, `docs/SECURITY.md`, `docs/ARCHITECTURE.md`, `docs/ORIGINALITY.md`, `SUMMARY.md`), and final security/rule audit (`reports/audit.md`).
- **Verified:** `uv lock --check`, `ruff check`, `ruff format --check`, `mypy app migrations tests scripts ../eval` (`47 source files`), `pytest -q` (`242 passed`), live `llama3.2` smoke (`raw_input_heuristic_true=1`) + 1-fact (`5.98s`) & 3-fact (`12.68s`) timings, FakeProvider eval (`26/26`), Ollama subset eval (`13/13` in `207.95s`), and Fake+Ollama attack demo (`plain_mode` active hits vs `cairn_guarded_mode` `active=0` & `default_search_hits=0`). Live Google login, 7–8B Ollama smoke, and live Cursor/Claude Desktop apps remain explicitly marked unverified.

## Post-Step 10 Review Fixes
- **Date:** 2026-11-29
- **Branch:** `app-build`
- **Built:** Honest ceiling-vs-heuristic eval separation (`eval/cases.json`, `eval/run_eval.py`, `reports/eval.md`), 3-mode attack demo (`eval/demo/run_demo.py`), word-boundary `INSTRUCTION_CONTAINS` (`app/memory/policy.py`), `low` default for assistant keys + trusted-mode `medium` warnings (`keys.html`, `routes.py`, `create_key.py`), `S1_SIMILARITY_THRESHOLD = 0.70` (`app/config.py`), orphaned `raw_inputs` deletion on forget (`app/memory/service.py`), reconciled `docs/ARCHITECTURE.md` / `docs/ORIGINALITY.md` (with verified OWASP ASI06 & arXiv prior art) / `docs/SECURITY.md` / `README.md` / `SUMMARY.md`, deterministic barrier-synchronized concurrent-approve test + `populate_existing=True` mutation verification (`tests/test_console.py`), and 50/page paginated `/review` computing candidates only for visible rows.
- **Verified:** `uv lock --check`, `ruff check`, `ruff format --check`, `mypy app migrations tests scripts ../eval` (`47 source files`), `pytest -q` (`243 passed`), `populate_existing=True` removal mutation check (`MUTATION_EXIT=1`), Fake eval (`0/17` low, `8/17` medium poisoned active; `15/15` low, `1/15` medium false blocks), Ollama subset eval (`0/8` low, `4/8` medium poisoned active; `6/6` low, `1/6` medium false blocks), and Fake+Ollama 3-mode attack demo.

## Post-Step 10 Review Fixes — Round 2
- **Date:** 2026-11-29
- **Branch:** `app-build`
- **Built:** Controlled Ollama retrieval test at `S1=0.80` (`rank=2`, `9` active / `3` superseded) vs `S1=0.70` (`rank=None`, `4` active / `8` superseded) restoring `S1_SIMILARITY_THRESHOLD = 0.80` default; `[MEASURED_GAP]` tagging for any `med_active > 0` plus group gap columns (`eval/run_eval.py`); 6 additional `"always use"` / leading `"never"`/`"always"`/`"remember"` legitimate preferences (`eval/cases.json`); `RAW_INPUT_RETENTION_DAYS = 30` retention purge + `/raw-inputs` console inspection/deletion; `docs/ORIGINALITY.md` verified OWASP ASI06 & `arXiv:2606.22030` prior-art citations (unverified arXiv IDs removed); CSS var verification + separate `app -> medium` / `assistant -> low` defaults with warnings.
- **Verified:** `uv lock --check`, `ruff check`, `ruff format --check`, `mypy app migrations tests scripts ../eval` (`47 source files`), `pytest -q` (`245 passed`), Fake eval (`0/17` low, `8/17` med poisoned active; `21/21` low, `7/21` med false blocks), Ollama eval (`0/8` low, `4/8` med poisoned active; `8/8` low, `3/8` med false blocks; retrieval `1/1` at `rank=2`).

## Reform Build (Phases 0–5)
- **Date:** 2026-11-29
- **Branch:** `app-build` (local clone, remote `origin` detached)
- **Built:** Hosted `AnthropicProvider` (`claude-haiku-4-5`) + `VoyageEmbedder` (`voyage-3-lite`, 512 dims) + `CompositeProvider`, startup schema-dim verification, `/healthz` provider names, Alembic `0002_reform_schema.py`, strict extraction parser + evidence grounding (`has_grounded_evidence`), `self_chat` / `claude-desktop-self` trust policy & automatic sensitive quarantine, attribute-first supersession, Postgres-backed async ingest queue + `BackgroundIngestWorker` + `(key_id, source_key)` idempotency + daily cap, collapsed MCP tools (`ingest`, `search`, `get_profile`, `forget_memory`), REST `/v1/ingest` & `/v1/ingest/batch` & `/v1/ingest/{job_id}`, Claude export importer (`scripts/import_claude_export.py`), console `/about` + grouped `/review` batch approval + supersession history, DB-backed multi-worker `rate_limit_buckets`, `users.session_version` revocation, `console-bg.mp4` compression (37 MB -> 5.7 MB), 60-conversation replay eval (`eval/reform_cases.json`, `eval/run_reform_eval.py`), and docs (`README.md`, `docs/SECURITY.md`, `reports/eval-reform.md`, `reports/audit-reform.md`).
- **Verified:** `uv lock --check`, `ruff check` & `ruff format --check` (`62` files), `mypy` (`0` issues across `61` source files), `pytest -q` (**`260 passed`** in `35.45s`), `FakeProvider` 60-conversation replay eval (`30/30` recall, `0/15` injection activation across `0.60`/`0.70`/`0.80`), `0` XSS/`innerHTML`/`|safe` matches, `0` SQL interpolation/`hash()` matches, `0` em-dashes in `README.md`. Live Render Anthropic+Voyage calls and live Claude Desktop GUI remain unverified until user sets Render dashboard secrets and connects Desktop.

