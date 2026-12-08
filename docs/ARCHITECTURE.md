# Architecture

## Layer Overview

```
HTTP / ASGI Request
  ├── RequestLoggingMiddleware (metadata only; no body/query/Authorization; probe 404s at DEBUG)
  ├── IPRateLimitMiddleware (IP_RATE_LIMIT_PER_MIN=30 on public/unauth routes; TRUSTED_PROXY_CIDRS)
  ├── RequestBodyLimitMiddleware (256 KB shared body limit across /v1/* and /mcp)
  ├── Starlette SessionMiddleware (cairn_session, 12h HttpOnly/SameSite=lax/prod Secure)
  │
  ├── /healthz & HEAD /             (DB/pgvector/pending-jobs/worker-heartbeat health; 200 OK on HEAD /)
  ├── /.well-known/oauth-protected-resource* (deliberate 404 oauth_not_supported for static Bearer /mcp)
  ├── /v1/*  ── app/api/v1.py       (thin REST handlers; Bearer auth + rate limit in deps.py)
  ├── /mcp   ── app/mcp_server/     (mcp==2.3.0 stateless JSON Streamable HTTP + Bearer middleware)
  └── Console── app/console/        (Google OIDC + Jinja2 autoescaped HTML + CSRF + strict CSP)
                    │
                    ▼
          app/memory/service.py     (public orchestration, ACLs, key/review/browse/restore)
          ├── app/memory/pipeline.py (chunking, taint, locks, T1-T6, S1-S4)
          ├── app/memory/search.py   (pgvector HNSW iterative_scan + tsvector RRF)
          └── app/memory/policy.py   (single home of trust matrix & word-boundary heuristics)
                    │
        ┌───────────┴───────────┐
        ▼                       ▼
PostgreSQL 16 + pgvector    app/providers/
  (sync SQLAlchemy ORM)       ├── ollama.py (/api/embed, /api/chat)
                              └── fake.py   (offline test double)
```

## Edge Hardening, Health & Probes

- **Per-IP rate limiting (`IPRateLimitMiddleware`):** Enforces `IP_RATE_LIMIT_PER_MIN` (`30` default) per client IP per minute on `/healthz`, `/login`, `/auth/google/*`, `/.well-known/*`, and unauthenticated or unauthorized `POST /mcp` requests while preserving the `60/min` DB-backed per-key bucket (`RATE_LIMIT_REQUESTS_PER_MINUTE`) for authenticated callers. `X-Forwarded-For` is honored only when the immediate peer IP falls within `TRUSTED_PROXY_CIDRS`.
- **Health & readiness (`GET /healthz`, `HEAD /`):** `GET /healthz` checks DB reachability, `pgvector` version, pending `raw_inputs` job count, active provider names, and `BackgroundIngestWorker` heartbeat age; `HEAD /` returns an empty `200 OK` so Render default probes do not log `405`.
- **OAuth discovery probes (`/.well-known/oauth-protected-resource*`):** `GET /.well-known/oauth-protected-resource` and `GET /.well-known/oauth-protected-resource/mcp` deliberately return `404` (`oauth_not_supported`) because `/mcp` uses static console-minted Bearer keys with no OAuth 2.0 Authorization Server, and `RequestLoggingMiddleware` suppresses those probe `404` logs to `DEBUG`.

## Write Path (`add_memories` -> `ingest_memories`)

1. **Auth & connection hygiene:** REST `get_principal` and MCP `mcp_tool_session` verify the `Authorization: Bearer ck_...` SHA-256 hash (`app/auth/keys.py`), update `api_keys.last_used_at` at most once per `60` seconds (`timedelta(seconds=60)`), roll back the read-only auth transaction immediately so zero DB connections stay checked out during slow LLM calls, and check the per-key sliding-window rate limit (`60` req/min default).
2. **Pre-provider raw persistence:** Validate inputs (`content` <= `20,000` chars, `container_tag`, `source`), insert and **commit** the `raw_inputs` row first so provider timeouts or schema failures preserve the raw input without creating partial memories. Deleting all memories tied to a `raw_input_id` via `_delete_memory_with_event` deletes that orphaned `raw_inputs` row, and `RAW_INPUT_RETENTION_DAYS` (`30` default) supports user-scoped expired unreferenced `raw_inputs` cleanup.
3. **Chunking, tainting, and extraction:** Split `content` into <= `4,000`-char chunks (`MAX_CHUNK_CHARS = 4_000`), evaluate `matches_instruction_heuristic(chunk)` for chunk-level tainting (`tainted_by_chunk`), extract atomic facts via `provider.extract(chunk)` (up to `20` facts per add, `MAX_FACTS_PER_ADD = 20`), drop facts over `300` characters individually (`MAX_FACT_CHARS = 300`), and batch-embed all surviving facts in one `provider.embed(..., task="search_document")` call.
4. **Locked write transaction (`T1–T6`, `S1–S3`):** Set `SET LOCAL lock_timeout = '5s'`, `SET LOCAL idle_in_transaction_session_timeout = '60s'`, and take a transaction-scoped advisory lock per `(user_id, container_tag)` (`acquire_container_lock`).
   - Compute `effective_trust` (`T1`) and `is_instruction` (`T3`).
   - Quarantine directly (skipping S1–S3 per `T5`) when ineligible under `T2`, respecting `MAX_QUARANTINED_PER_KEY` (`100` default; over-quota quarantined facts drop cleanly via `quarantine_dropped`).
   - For eligible-active facts, query up to `5` active same-user/same-container S1 candidates (`cosine_similarity >= 0.80` via `S1_SIMILARITY_THRESHOLD = 0.80`), consume from the `25`-call judge budget (`MAX_JUDGE_CALLS_PER_ADD = 25`, failing closed to `status="quarantined", reason="judge_skipped"` if candidates remain when budget hits zero), corroborate duplicates (`S2`/`T6`), or supersede/quarantine contradictions (`S3`).

### Async Ingest Worker & Lease Recovery

- **Lease & heartbeat (`INGEST_HEARTBEAT_SECONDS = 30.0`):** `BackgroundIngestWorker` claims `pending` `raw_inputs` rows via `FOR UPDATE SKIP LOCKED`, stamps `locked_at` and `locked_by`, and refreshes `locked_at` on a daemon heartbeat thread while extraction runs.
- **Stale-lock reaper (`INGEST_STALE_LOCK_SECONDS = 300`, `INGEST_REAPER_INTERVAL_SECONDS = 60.0`):** Periodically reclaims `processing` jobs whose `locked_at` is older than `INGEST_STALE_LOCK_SECONDS` (or `NULL`), either scheduling a retry or marking `failed` at max attempts and emitting content-free `requeued` / `job_failed` `memory_events`.
- **Graceful shutdown (`INGEST_SHUTDOWN_GRACE_SECONDS = 2.0`):** On worker stop / `SIGTERM` lifespan shutdown, waits up to `INGEST_SHUTDOWN_GRACE_SECONDS` for the active job to finish and releases any remaining `locked_by` leases back to `pending` without incrementing `attempts`.
- **Double-write fence (`JobLockLostError`):** Before persisting extracted memories, `pipeline.py` re-checks `raw_inputs` (`status == "processing"` and `locked_by == expected_worker_id`) under `FOR UPDATE`, rolling back via `JobLockLostError` if ownership was lost.
- **Console requeue (`POST /raw-inputs/{raw_input_id}/requeue`):** Authenticated console users can requeue their own failed/stuck `raw_inputs` (resetting `attempts = 0`, `status = "pending"`, clearing lease fields, and recording a `requeued` `memory_events` entry).

## Read Path (`search_memories`, `get_profile`, `list_memories`, `get_memory_detail`)

- **Hybrid vector + full-text RRF (`app/memory/search.py`):** Embeds query with `task="search_query"`, executes `SET LOCAL hnsw.iterative_scan = strict_order`, fetches top `CANDIDATE_POOL_SIZE = 50` vector matches ordered by `embedding <=> query_vec` and top `50` full-text matches via `func.websearch_to_tsquery("english", q)` + `func.ts_rank_cd(Memory.tsv, tsq)`, merges with `RRF = 1/(60 + vrank) + 1/(60 + krank)` (`RRF_K = 60`), multiplies by `TRUST_WEIGHTS` (`high = 1.0`, `medium = 0.9`, `low = 0.6`) and exponential recency decay `max(0.5, exp(-age_days / 180.0))` (`RECENCY_HALFLIFE_DAYS = 180.0`, `MIN_RECENCY_FACTOR = 0.5`), and filters quarantined rows out unless `include_unverified=True` (disabled for `/mcp` and `assistant` keys).
- **Profile (`get_profile`):** Up to `20` active `stable` facts + up to `20` active `recent` facts from the last `30` days (`PROFILE_ITEM_LIMIT = 20`, `PROFILE_DYNAMIC_DAYS = 30`).
- **List & Detail:** Keyset `(created_at, id)` cursor pagination (`DEFAULT_LIST_LIMIT = 20`, `MAX_LIST_LIMIT = 100`), returning `403 forbidden_by_trust` on `assistant` key non-active reads and `404 not_found` across users (`T11`).

## Web Console & Auth (`app/console/`, `app/auth/`)

- `/auth/google/login` and `/auth/google/callback` run Authlib OIDC (`state` + `nonce`), delegate sync user upsert via `anyio.to_thread.run_sync`, call `rotate_login_session` (clearing session and issuing fresh `csrf_token`), and store only `user_id` + `csrf_token` in a 12-hour `cairn_session` cookie.
- Console routes (`/keys`, `/review`, `/memories`, `/raw-inputs`) render autoescaped Jinja2 HTML with strict CSP (`default-src 'none'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'`), per-POST CSRF checks, paginated `/review` (`50` items/page via `REVIEW_QUEUE_PAGE_SIZE`, computing read-only similar-active candidates only for visible rows), S4 `approve_memory` (`with_for_update().execution_options(populate_existing=True)` under lock, `respect_trust_comparison=False`), console-only `superseded` memory restore, and `/raw-inputs` inspection, single-row delete, and retention purge (`RAW_INPUT_RETENTION_DAYS = 30`). New `assistant` keys default to `max_trust = "low"` while `app` keys default to `max_trust = "medium"`, with `medium` on assistants documented as trusted mode.

## Data Model

```
users (id, google_sub UNIQUE, email, name, created_at)
  │
  ├──< api_keys (id, user_id FK, name, kind[assistant|app], max_trust[low|medium|high],
  │              key_prefix, key_hash UNIQUE, created_at, last_used_at, revoked_at)
  │
  ├──< raw_inputs (id, user_id FK, container_tag, content, declared_source, key_id FK, created_at)
  │
  ├──< memories (id, user_id FK, container_tag, fact[1..300], kind[stable|recent],
  │              embedding VECTOR(768) + HNSW cosine index,
  │              tsv TSVECTOR GENERATED ALWAYS + GIN index,
  │              source, declared_trust, effective_trust, is_instruction,
  │              status[active|quarantined|superseded|rejected],
  │              superseded_by SELF-FK ON DELETE SET NULL,
  │              corroboration_count, raw_input_id FK ON DELETE SET NULL, created_by_key_id FK,
  │              approved_at, approved_by_user, created_at, updated_at)
  │
  └──< memory_events (id BIGSERIAL, user_id FK, memory_id FK ON DELETE SET NULL,
                      event[created|quarantined|corroborated|superseded|approved|rejected|forgotten],
                      actor, detail JSONB /* content-free */, created_at)
```
