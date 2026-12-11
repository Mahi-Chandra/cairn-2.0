# Architecture

## Layer Overview

```
HTTP / ASGI Request
  ├── RequestLoggingMiddleware      (method/path/status/cairn_key_id/duration_ms; probe 404s at DEBUG)
  ├── IPRateLimitMiddleware       (IP_RATE_LIMIT_PER_MIN=30 on public/unauth routes; TRUSTED_PROXY_CIDRS)
  ├── RequestBodyLimitMiddleware  (MAX_REQUEST_BODY_BYTES=256 KB across REST and /mcp)
  ├── Starlette SessionMiddleware (cairn_session, 12h HttpOnly/SameSite=lax/prod Secure)
  │
  ├── /healthz & HEAD /           (DB/pgvector >=0.8.0/pending jobs/worker heartbeat; 200 OK on HEAD /)
  ├── /.well-known/oauth-protected-resource* (deliberate 404 oauth_not_supported for static Bearer /mcp)
  ├── /v1/*   ── app/api/v1.py    (thin REST handlers; Bearer auth + DB rate limit in deps.py)
  ├── /mcp    ── app/mcp_server/  (mcp==2.3.0 stateless JSON Streamable HTTP + MCPBearerAuthMiddleware)
  └── Console ── app/console/     (Google OIDC + Jinja2 autoescaped HTML + CSRF + strict CSP)
                    │
                    ▼
          app/memory/service.py      (public orchestration, ACLs, key/review/about/browse/restore)
          ├── app/memory/pipeline.py (chunking, taint, grounded evidence, locks, T1-T6, S1-S3)
          ├── app/memory/worker.py   (BackgroundIngestWorker, FOR UPDATE SKIP LOCKED, heartbeat/reaper)
          ├── app/memory/search.py   (pgvector HNSW iterative_scan + tsvector RRF)
          └── app/memory/policy.py   (trust matrix, self_chat gating, single-valued attrs, heuristics)
                    │
        ┌───────────┴───────────┐
        ▼                       ▼
PostgreSQL + pgvector       app/providers/
  (sync SQLAlchemy ORM,       ├── anthropic.py  (POST /v1/messages, claude-haiku-4-5, JSON Schema)
   VECTOR(512) HNSW cosine)   ├── voyage.py     (POST /v1/embeddings, voyage-3-lite, 512-dim)
                              ├── factory.py    (CompositeProvider combining chat + embed backends)
                              ├── ollama.py     (optional local/backfill: llama3.2, nomic-embed-text)
                              └── fake.py       (offline deterministic test double)
```

## Edge Hardening, Probes & Startup Validation

- **Startup invariants (`validate_startup_settings`, `lifespan`):** Verifies `EMBED_DIM == EXPECTED_EMBED_DIM` (`512`) against the database `VECTOR(512)` schema (`verify_embedding_schema_dim`), enforces `pgvector >= 0.8.0` (`MIN_PGVECTOR_VERSION`), rejects the placeholder `SESSION_SECRET` in `ENV=prod`, and verifies `ANTHROPIC_API_KEY` / `VOYAGE_API_KEY` when `anthropic` / `voyage` providers are active.
- **Per-IP rate limiting (`IPRateLimitMiddleware`):** Enforces `IP_RATE_LIMIT_PER_MIN` (`30` default) per client IP per minute on `/healthz`, `/login`, `/auth/google/*`, and `/.well-known/*`, while `MCPBearerAuthMiddleware` applies the same per-IP bucket to unauthenticated or malformed Bearer requests on `/mcp`. `X-Forwarded-For` is honored (right-to-left) only when the immediate peer falls inside `TRUSTED_PROXY_CIDRS`. Authenticated `/v1/*` and `/mcp` callers use the Postgres-backed per-key bucket (`rate_limit_buckets`, `RATE_LIMIT_REQUESTS_PER_MINUTE=60`).
- **Body limit & logging (`RequestBodyLimitMiddleware`, `RequestLoggingMiddleware`):** Enforces `MAX_REQUEST_BODY_BYTES` (`262,144` bytes) across `/v1/*` and `/mcp`. `RequestLoggingMiddleware` logs only `method`, `path`, `status`, `key_id` (`cairn_key_id`), and `duration_ms`—never request bodies, query params, or `Authorization` headers (`T10`).
- **Health & OAuth discovery (`GET /healthz`, `HEAD /`, `/.well-known/oauth-protected-resource*`):** `GET /healthz` reports DB reachability, `pgvector` version, active `llm`/`embeddings` provider names (`get_provider_health_names`), `BackgroundIngestWorker` heartbeat age (`worker_last_heartbeat_age_seconds`), and pending/processing `raw_inputs` job count (`pending_jobs`). `HEAD /` returns an empty `200 OK` for platform probes. `GET /.well-known/oauth-protected-resource` and `GET /.well-known/oauth-protected-resource/mcp` deliberately return `404` (`oauth_not_supported`) because `/mcp` uses static Bearer keys; `RequestLoggingMiddleware` logs those `404` probes at `DEBUG`.

## Providers (`app/providers/`)

- **Production stack (`CompositeProvider`):** `LLM_PROVIDER=anthropic` resolves `get_effective_embedding_provider` to `"voyage"` (overridable via `EMBEDDING_PROVIDER`) and pairs `AnthropicProvider` with `VoyageEmbedder` behind `LLMProvider`:
  - **`AnthropicProvider` (`claude-haiku-4-5` via `EXTRACT_MODEL`):** Calls `POST /v1/messages` (`anthropic-version: 2023-06-01`, `temperature: 0`, `max_tokens: EXTRACTION_MAX_OUTPUT_TOKENS` = `800`) with `output_config.format` set to `"json_schema"` (`_EXTRACT_JSON_SCHEMA`, `_JUDGE_JSON_SCHEMA`). Extraction wraps untrusted input in `<untrusted_message>` tags and parses responses through `parse_structured_extraction_json` (`MAX_EXTRACTION_CANDIDATES = 10`, `MAX_EXTRACTION_RESPONSE_BYTES = 65,536`).
  - **`VoyageEmbedder` (`voyage-3-lite`, `EMBED_DIM=512`):** Calls `POST /v1/embeddings` with `truncation: true` and `input_type` mapped from `EmbedTask` (`"search_document"` -> `"document"`, `"search_query"` -> `"query"`), validates finite `512`-dimensional vectors, and L2-normalizes each vector.
- **Local / offline backfill (`OllamaProvider`, `FakeProvider`):** `OllamaProvider` (`llama3.2` for chat/judge via `POST /api/chat`, `nomic-embed-text` for embeddings via `POST /api/embed` with task prefixing) remains available for local/offline runs (`LLM_PROVIDER=ollama`) and offline backfill (`server/scripts/reembed_memories.py`). `FakeProvider` provides deterministic offline test vectors and extraction/judge behavior (`LLM_PROVIDER=fake`).

## Write Path: Async `/v1/ingest`, Sync `/v1/memories`, and `BackgroundIngestWorker`

### Auth & Connection Hygiene
REST (`get_principal`) and MCP (`mcp_tool_session`) verify the SHA-256 hash of `Authorization: Bearer ck_...` (`app/auth/keys.py`), update `api_keys.last_used_at` at most once per `60` seconds, roll back the read-only auth transaction before slow provider calls, and enforce the Postgres-backed per-key sliding minute bucket (`check_key_rate_limit_db`, `60` req/min default).

### Async Ingest Queue (`/v1/ingest`, `/v1/ingest/batch`, `/v1/ingest/{job_id}`)
- **`POST /v1/ingest` (`202` `IngestJobAcceptedResult`):** Validates `text` (<= `MAX_CONTENT_CHARS = 20_000`), `container_tag`, `origin` (`typed_by_user|pasted|tool_output`), and `source` (`claude_desktop|claude_code|export|other`). Resolves server-enforced `declared_source = resolve_ingest_source(principal.key_kind, origin)`.
- **`(key_id, source_key)` idempotency:** `_resolve_source_key` uses explicit `source_key` or `f"{conversation_id}:{message_id}"`. Inserts use `pg_insert(RawInput).on_conflict_do_nothing(...)` against partial unique index `uq_raw_inputs_key_source_key` (`key_id IS NOT NULL AND source_key IS NOT NULL`), returning the existing `job_id` and `status` with `deduplicated=True` on replay.
- **Daily extraction cap (`EXTRACTION_DAILY_CAP_PER_KEY = 500`):** `_is_key_over_daily_cap` counts today's non-`pending_extraction` rows for `key_id`; jobs accepted past the cap enter as `status="pending_extraction"` and are promoted FIFO to `"pending"` by `promote_capped_jobs` when quota is available.
- **`POST /v1/ingest/batch` (`202` `IngestBatchAcceptedResult`):** Enqueues up to `MAX_INGEST_BATCH_SIZE = 20` `IngestRequest` items for export/backfill ingestion.
- **`GET /v1/ingest/{job_id}` (`200` `IngestJobStatusResult`):** Returns user-scoped job `status`, `attempts`, `last_error`, `created_at`, `processed_at`, and `counts` without leaking raw or extracted fact text (`T10`, `T11`).

### Synchronous Path (`POST /v1/memories`)
`ingest_memories` persists and commits a `raw_inputs` row (`status="completed"`) **before** calling `process_raw_input_extraction` so provider errors never lose raw input or create partial memories.

### `BackgroundIngestWorker` (`app/memory/worker.py`)
- **Claim & heartbeat:** Polls every `INGEST_WORKER_POLL_SECONDS` (`1.0s`), claims due `"pending"` rows via `claim_next_pending_job` (`FOR UPDATE SKIP LOCKED`, stamping `status="processing"`, `locked_at`, `locked_by`), and refreshes `locked_at` every `INGEST_HEARTBEAT_SECONDS` (`30.0s`) on a daemon heartbeat thread (`refresh_job_heartbeat`).
- **Stale-lock reaper:** Every `INGEST_REAPER_INTERVAL_SECONDS` (`60.0s`), `reap_stale_processing_jobs` reclaims `"processing"` jobs with `locked_at` older than `INGEST_STALE_LOCK_SECONDS` (`300s`) or `NULL`, incrementing `attempts` and either requeuing (`event="requeued"`) or marking `status="failed"` at `max_attempts = 5` (`event="job_failed"`), emitting content-free `MemoryEvent` rows.
- **Retry backoff:** `schedule_raw_input_retry` stores sanitized exception class names (`attempts < 5`) with bounded exponential backoff `min(300, 5 * 2**(attempts - 1))` seconds, or marks `"failed"` at `5` attempts.
- **Graceful `SIGTERM` shutdown:** `_sigterm_worker_stop` triggers `BackgroundIngestWorker.stop(timeout=INGEST_SHUTDOWN_GRACE_SECONDS)` (`2.0s`), waits up to the grace period, and calls `release_worker_jobs` to return any remaining `"processing"` rows held by `worker_id` back to `"pending"` without incrementing `attempts`.
- **Double-write fence (`JobLockLostError`):** Inside the container-locked persistence transaction, `process_raw_input_extraction` re-checks `RawInput` (`status == "processing"` and `locked_by == expected_worker_id`) under `FOR UPDATE`, rolling back via `JobLockLostError` if ownership was lost (and `process_next_job` re-checks `_fetch_job_for_update` before marking `"completed"`).

## Extraction, Trust Policy & Supersession (`T1–T6`, `S1–S4`, `self_chat`)

1. **Chunking & tainting (`_extract_facts_from_content`):** Splits `content` into <= `MAX_CHUNK_CHARS = 4_000` chunks, checks `is_instruction_like(chunk, extractor_flag=False, origin=origin, source=source)` for chunk-level tainting (`tainted_by_chunk`), extracts facts via `provider.extract(chunk)` up to `MAX_FACTS_PER_ADD = 20`, drops blank or > `MAX_FACT_CHARS = 300` facts (`dropped`), and enforces grounded evidence (`has_grounded_evidence(item.evidence, content)`). Ungrounded candidates are dropped (`ungrounded_dropped`). Surviving facts are embedded in one `provider.embed(..., task="search_document")` batch.
2. **Container-locked write transaction (`T1–T6`):** Sets `SET LOCAL lock_timeout = '5s'`, `SET LOCAL idle_in_transaction_session_timeout = '60s'`, and acquires `acquire_container_lock(db, user_id, container_tag)` (`pg_advisory_xact_lock`).
   - **Source & trust (`T1`, `T3`):** `resolve_ingest_source` maps `(key_kind, origin)` to `SourceType`: `tool_output` -> `"tool_output"` (`low`), `pasted` -> `"user_document"` (`medium`), `typed_by_user` + `self_chat` key -> `"self_chat"` (`medium`), `typed_by_user` + other key -> `"user_message"` (`high`). Effective trust is `min(SOURCE_TRUST[source], key_max_trust)`. In `process_raw_input_extraction`, `is_instruction = is_instruction_like(fact_item.fact, extractor_flag=fact_item.is_instruction or tainted_by_chunk, origin=origin, source=source)` delegates to `classify_instruction`, combining `matches_instruction_heuristic`, `classify_instruction_subject` (`_DISQUALIFIER_PATTERNS` checked first), LLM judge/chunk-taint `extractor_flag`, and `origin == "typed_by_user"` (`source in (None, "user_message", "self_chat")`).
   - **Non-`self_chat` gating (`decide_initial_status`):** Auto-quarantines `sensitive=True` facts (`"sensitive_fact"`) and facts failing `T2` (`>= medium`, or `>= high` when `is_instruction`).
   - **`self_chat` gating (`decide_self_chat_initial_status`):** Applies verbatim fallback evidence check (`has_grounded_evidence(fact_item.fact, raw_input.content)` if `evidence is None`), then quarantines if `client_source == "export"` (`"export_backfill"`), `effective_trust == "low"` (`"low_effective_trust"`), `origin != "typed_by_user"` (`"non_typed_origin"`), `sensitive=True` (`"sensitive_fact"`), `is_instruction=True` (`"instruction_requires_high_trust"`), or `confidence < SELF_CHAT_CONFIDENCE_THRESHOLD` (`0.8`) without `explicit_intent=True` (`"low_confidence"`).
   - **Quarantine quota (`T5`):** Quarantined facts skip S1–S3 (`T5`) and respect `MAX_QUARANTINED_PER_KEY` (`100` default; excess facts drop cleanly as `quarantine_dropped`).
3. **Attribute-first & cosine supersession (`resolve_and_store_active_fact`, `S1–S3`):**
   - `find_supersession_candidates` queries up to `SUPERSESSION_CANDIDATE_LIMIT = 5` active same-`(user_id, container_tag)` candidates: first matching `(subject, attribute)` when `attribute != "other"`, then filling remaining slots by `embedding.cosine_distance(...) <= (1 - S1_SIMILARITY_THRESHOLD) + 1e-6` (`S1_SIMILARITY_THRESHOLD = 0.80`, calibrated in Step 3).
   - Consumes from `MAX_JUDGE_CALLS_PER_ADD = 25` (`provider.judge`), failing closed to `status="quarantined", reason="judge_skipped"` if the budget exhausts with remaining candidates.
   - **Duplicates (`S2`, `T6`):** Increment `corroboration_count` and emit `"corroborated"` without raising trust.
   - **Contradictions (`S3` & `self_chat`):** Any match on `SINGLE_VALUED_ATTRIBUTES` (`{"location", "employer", "school"}`) for the same `(subject, attribute)` is treated as contradicting unless judged `"duplicate"`. On the `self_chat` path (`quarantine_on_conflict=True`), any contradiction quarantines the new fact (`reason="self_chat_attribute_conflict"`, `conflicting_memory_ids` in event `detail`) for owner S4 review instead of auto-superseding. Otherwise, equal/higher-trust new facts become `"active"` and supersede conflicting rows (`status="superseded"`, `superseded_by`), while lower-trust new facts are quarantined (`"lower_trust_contradiction"`).

## Read Path & MCP Server (`/v1/search`, `/v1/profile`, `/mcp`)

- **Hybrid search (`app/memory/search.py`):** Embeds query with `task="search_query"`, executes `SET LOCAL hnsw.iterative_scan = strict_order`, fetches top `CANDIDATE_POOL_SIZE = 50` vector matches (`embedding <=> query_vec`) and top `50` full-text matches (`websearch_to_tsquery("english", q)` + `ts_rank_cd(Memory.tsv, tsq)`), merges with `RRF = 1/(60 + vrank) + 1/(60 + krank)` (`RRF_K = 60`), scales by `TRUST_WEIGHTS` (`high=1.0`, `medium=0.9`, `low=0.6`) and `max(0.5, exp(-age_days / 180.0))` (`RECENCY_HALFLIFE_DAYS = 180.0`, `MIN_RECENCY_FACTOR = 0.5`), and excludes quarantined rows unless `include_unverified=True` (forced `False` for `assistant` keys and `/mcp`).
- **Profile (`get_profile`):** Up to `PROFILE_ITEM_LIMIT = 20` active static facts (`stable|fact|preference|decision|project|goal`) and up to `20` active `recent` facts from the last `PROFILE_DYNAMIC_DAYS = 30` days (`T4`, `T11`).
- **List & detail (`GET /v1/memories`, `GET /v1/memories/{memory_id}`):** Keyset `(created_at, id)` pagination (`DEFAULT_LIST_LIMIT = 20`, `MAX_LIST_LIMIT = 100`), returning `403 forbidden_by_trust` for non-active reads with `assistant` keys and `404 not_found` across users (`T11`).
- **MCP Server (`app/mcp_server/server.py`):** Mounted at `/mcp` (`stateless_http=True`, `json_response=True`; DNS rebinding protection enabled in `ENV=prod` via `get_mcp_allowed_hosts_and_origins`). Exposes 4 tools:
  - `ingest`: calls `service.enqueue_ingest` and formats `format_ingest_job_result` (job ID/status only, no extracted text).
  - `search`: calls `service.search_memories(..., include_unverified=False)` (`T4`) and wraps results in `MEMORY_DATA_HEADER` + `<memories_data>` (`T9`, escaping `<`, `[`, `]`, and `Cf` chars).
  - `get_profile`: calls `service.get_profile` (active-only per `T4`) and wraps static/dynamic blocks in `MEMORY_DATA_HEADER` + `<memories_data>` (`T9`).
  - `forget_memory`: calls `service.forget_as_key` (`T8` ceiling check, `T11` user scope).
  - `CairnMCPServer` overrides `call_tool` to sanitize Pydantic `ValidationError` into fixed `_FIXED_ERROR_MESSAGES["invalid_request"]`, while `_mcp_error_boundary` maps domain/provider/unexpected errors to fixed strings (`T10`); `_format_unverified_section` supports `UNVERIFIED:` / `<unverified_data>` formatting while omitting instruction-like quarantined fact text.

## Web Console & Auth (`app/console/`, `app/auth/`)

- **Google OIDC & sessions:** `/login`, `/auth/google/login`, and `/auth/google/callback` run Authlib OIDC (`state` + `nonce`), upsert users off-thread (`anyio.to_thread.run_sync`), rotate the session (`rotate_login_session`), and store `user_id`, `session_version`, and `csrf_token` in a 12-hour `cairn_session` cookie. `/logout` and `POST /sessions/revoke-all` (bumping `User.session_version`) require CSRF.
- **Console routes (all CSRF-protected on `POST`, strict CSP `default-src 'none'; ...`):**
  - `GET /about`: `get_console_about_summary` groups active memories by `FACT_ATTRIBUTES`, attaches `SupersededHistoryEntry` lists, and displays `ActivitySummary`.
  - `GET /keys`, `POST /keys`, `POST /keys/{key_id}/revoke`, `POST /keys/{key_id}/reject-quarantined`: manages user keys (`assistant` defaults `max_trust="low"`; `app` and `self_chat` default `max_trust="medium"`).
  - `GET /review`, `POST /review/approve-batch`, `POST /review/{memory_id}/approve`, `POST /review/{memory_id}/reject`: paginated (`REVIEW_QUEUE_PAGE_SIZE = 50`) quarantined queue grouped by `(client_source, conversation_id)` with read-only `similar_active_facts`; S4 approval runs `approve_memory` (`with_for_update().execution_options(populate_existing=True)` under container lock, `respect_trust_comparison=False`).
  - `GET /memories`, `POST /memories/{memory_id}/edit` (re-embeds edited fact via `provider.embed`), `POST /memories/{memory_id}/restore` (console-only restore of `superseded` memory), `POST /memories/{memory_id}/forget` (hard delete per `T8`/`S5`).
  - `GET /raw-inputs`, `POST /raw-inputs/{raw_input_id}/requeue` (resets `status="pending"` and `attempts=0` when `"failed"`), `POST /raw-inputs/{raw_input_id}/delete` (detaches `memories.raw_input_id`), `POST /raw-inputs/purge-expired` (`RAW_INPUT_RETENTION_DAYS = 30`).

## Data Model (`server/app/models.py`)

```
users (id, google_sub UNIQUE, email, name, session_version, created_at)
  │
  ├──< api_keys (id, user_id FK, name, kind[assistant|app|self_chat],
  │              max_trust[low|medium|high], key_prefix, key_hash UNIQUE,
  │              created_at, last_used_at, revoked_at)
  │     └──< rate_limit_buckets (key_id FK PK, window_minute BIGINT PK, count)
  │
  ├──< raw_inputs (id, user_id FK, container_tag, content, declared_source,
  │                origin[typed_by_user|pasted|tool_output],
  │                client_source[claude_desktop|claude_code|export|other],
  │                conversation_id, message_id, source_key, explicit_intent,
  │                status[pending|pending_extraction|processing|completed|failed],
  │                attempts, next_attempt_at, last_error, locked_at, locked_by,
  │                processed_at, extraction_counts JSONB, key_id FK, created_at)
  │      Indexes: uq_raw_inputs_key_source_key (partial UNIQUE on key_id, source_key),
  │               ix_raw_inputs_queue (status, next_attempt_at),
  │               ix_raw_inputs_status_locked_at (status, locked_at),
  │               ix_raw_inputs_key_created (key_id, created_at)
  │
  ├──< memories (id, user_id FK, container_tag, fact[1..300],
  │              kind[stable|recent|fact|preference|decision|project|goal],
  │              attribute[location|employer|school|project|preference|goal|other],
  │              subject, confidence, sensitive,
  │              embedding VECTOR(512) + ix_memories_embedding_hnsw (HNSW vector_cosine_ops),
  │              tsv TSVECTOR GENERATED ALWAYS + ix_memories_tsv_gin (GIN),
  │              source, client_source, conversation_id, message_id,
  │              declared_trust, effective_trust, is_instruction,
  │              status[active|quarantined|superseded|rejected],
  │              superseded_by SELF-FK ON DELETE SET NULL, corroboration_count,
  │              raw_input_id FK ON DELETE SET NULL, created_by_key_id FK ON DELETE SET NULL,
  │              created_at, updated_at, approved_at, approved_by_user)
  │      Indexes: ix_memories_user_container_status (user_id, container_tag, status),
  │               ix_memories_user_container_attr (user_id, container_tag, status, subject, attribute),
  │               ix_memories_embedding_hnsw, ix_memories_tsv_gin
  │
  └──< memory_events (id BIGSERIAL, user_id FK, memory_id FK ON DELETE SET NULL,
                      event[created|quarantined|corroborated|superseded|approved|
                            rejected|forgotten|requeued|job_failed],
                      actor, detail JSONB /* content-free */, created_at)
         Index: ix_memory_events_user_memory (user_id, memory_id)
```
