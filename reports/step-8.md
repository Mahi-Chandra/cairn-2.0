# Step 8 Report — Console & Pre-Step 8 Hardening

## 1. Summary
- **Pre-Step 8 fixes (`07431f6`)** hardened quota and concurrency behavior (`AddCounts.quarantine_dropped` graceful skip on over-quota quarantined facts, `MAX_JUDGE_CALLS_PER_ADD = 25` with `AddCounts.judge_skipped`, `lock_timeout='5s'` and `idle_in_transaction_session_timeout='60s'` in the write transaction), added `assistant` key quarantine/rejected read restrictions (`403 forbidden_by_trust` while keeping `404` across users), added `Retry-After: 60` on 429s, sanitized `[` and `]` inside MCP fact strings, derived production MCP allowed hosts/origins from `BASE_URL`, updated Claude Desktop snippets to `--header "Authorization:${AUTH_HEADER}"`, and extended `server/scripts/ollama_smoke.py` with `matches_instruction_heuristic` counts.
- **Step 8 Console (`aa3fdf6`, `802fddc`, `90e78fe`, `91046f4`, `38ba3f2`)** added Authlib Google OAuth (`state` + `nonce`), signed `cairn_session` cookies (`HttpOnly`, `SameSite=lax`, `7d` `Max-Age`, `Secure` in prod) with post-login session & CSRF rotation, per-POST CSRF verification (`secrets.compare_digest`), dependency-free autoescaped Jinja2 pages with strict CSP headers (`/login`, `/keys`, `/review`, `/memories`), API key creation (showing raw key once, default `medium` ceiling explained inline), revocation, bulk-reject of per-key quarantined facts, console S4 human review approve/reject, console browse & hard-delete forget, and offline OIDC/console security tests.

## 2. Files

### Pre-Step 8 (`07431f6`)
- `DECISIONS.md` (updated)
- `README.md` (updated `mcp-remote` header snippet and live client test status)
- `reports/step-6.md` (updated `mcp-remote` snippet and live client test status)
- `server/app/api/v1.py` (exposed `quarantine_dropped`, `judge_skipped`, `assistant` `forbidden_by_trust`)
- `server/app/config.py` (`MAX_JUDGE_CALLS_PER_ADD`, `BASE_URL`-derived prod MCP allowed hosts/origins)
- `server/app/errors.py` (`Retry-After: 60` on HTTP `429` responses)
- `server/app/mcp_server/auth.py` (`Retry-After: 60` on MCP `429` rate limit responses)
- `server/app/mcp_server/server.py` (replaced `[` and `]` with `(` and `)` in MCP-formatted text; exposed `quarantine_dropped` and `judge_skipped`)
- `server/app/memory/pipeline.py` (graceful over-quota skip, 25-judge-call cap, `SET LOCAL lock_timeout` / `idle_in_transaction_session_timeout`)
- `server/app/memory/schemas.py` (`AddCounts.quarantine_dropped`, `AddCounts.judge_skipped`)
- `server/app/memory/service.py` (`assistant` key `include_unverified=False` and `403 forbidden_by_trust` enforcement)
- `server/scripts/ollama_smoke.py` (added `extract_injected_heuristic_true` count)
- `server/tests/test_api.py`, `server/tests/test_mcp.py`, `server/tests/test_search.py`, `server/tests/test_write_path.py` (updated and added coverage)

### Sub-agent 8A (`aa3fdf6`, `802fddc`)
- `server/app/auth/google.py` (created: `is_google_oauth_configured`, `get_google_redirect_uri`, `create_google_oauth_client` with optional `transport`, `upsert_google_user`)
- `server/app/auth/session.py` (created: `SESSION_COOKIE_NAME`, `SESSION_MAX_AGE_SECONDS`, `get_session_user_id`, `get_or_create_csrf_token`, `rotate_login_session`, `clear_session`, `verify_csrf_token`)
- `server/app/memory/pipeline.py` (updated `resolve_and_store_active_fact` with `existing_memory: Memory | None = None` for S4 console approval)
- `server/app/memory/service.py` (added `list_console_keys`, `create_console_key`, `revoke_console_key`, `list_review_queue`, `approve_memory`, `reject_memory`, `reject_all_quarantined_for_key`)

### Sub-agent 8B (`90e78fe`, `91046f4`)
- `server/app/console/__init__.py` (created)
- `server/app/console/routes.py` (created: `/`, `/login`, `/auth/google/login`, `/auth/google/callback`, `/logout`, `/keys`, `/keys/{id}/revoke`, `/keys/{id}/reject-quarantined`, `/review`, `/review/{id}/approve`, `/review/{id}/reject`, `/memories`, `/memories/{id}/forget`)
- `server/app/console/static/style.css` (created)
- `server/app/console/templates/base.html`, `login.html`, `keys.html`, `review.html`, `memories.html` (created)
- `server/app/main.py` (mounted `/console/static`, `console_router`, and Starlette `SessionMiddleware`)
- `server/app/memory/service.py` (allowed `container_tag: str | None = "default"` across user's memories in `list_memories` for console browse)

### Sub-agent 8C (`38ba3f2`)
- `server/tests/test_console.py` (created: offline Authlib + `httpx2.MockTransport` OIDC login/logout, session rotation & cookie flags, CSRF enforcement, T7 key isolation on console routes, key create/revoke/bulk-reject, S4 approve supersession/corroboration, HTML autoescaping XSS + CSP headers, console `forget_as_console` T8/T11/S5)

### Step 8 Wrap-Up
- `DECISIONS.md` (updated with Step 8 entries)
- `BUILD_LOG.md` (updated with Step 8 entry)
- `reports/step-8.md`, `reports/step-8.diff`, `reports/step-8-files.md` (created)

## 3. Libraries checked
- `authlib 1.9.10` (`authlib.integrations.starlette_client`, `authlib.integrations.httpx_client.utils`): verified `StarletteOAuth2App` handles `state` + `nonce` automatically via `StarletteAppMixin` and `AsyncOpenIDMixin`, `AsyncOAuth2Client` subclasses `httpx2.AsyncClient`, and `client_kwargs["transport"]` passes cleanly via `HTTPX_CLIENT_KWARGS`.
- `joserfc 1.8.0` (`joserfc.errors.JoseError`, `joserfc.errors.InvalidClaimError`, `joserfc.jwk`, `joserfc.jwt`): verified `authlib 1.9.10` delegates ID token signature and `nonce` verification to `joserfc` and raises `joserfc.errors.InvalidClaimError` (`JoseError` subclass) on `nonce` mismatch.
- `httpx2 2.16.2` (`httpx2.MockTransport`): verified `authlib 1.9.10` uses `httpx2` internally rather than `httpx`, so `httpx2.MockTransport` is required for offline OIDC tests (`respx` only hooks `httpx`).
- `starlette 1.10.0` (`starlette.middleware.sessions.SessionMiddleware`): verified `session_cookie`, `max_age`, `same_site`, and `https_only` constructor flags; `SessionMiddleware` always sets `HttpOnly` on cookie serialization.
- `itsdangerous 2.2.0`: backing `TimestampSigner` used by `SessionMiddleware`.
- `jinja2 3.1.6`: verified `select_autoescape(enabled_extensions=("html", "xml"), default_for_string=True)` escapes `<`, `>`, `&`, `"`, and `'` automatically.
- `anyio 4.16.0`: verified `anyio.to_thread.run_sync` used to keep SQLAlchemy user upsert sync inside async OAuth callback.
- **Pre-Step 8 Ollama verification (`llama3.2` + `nomic-embed-text`):** Live `scripts/ollama_smoke.py` and live 20-fact `add_memories` ran cleanly (`90.22s` with `OllamaProvider(timeout=240.0)`; `ReadTimeout` at default `timeout=60.0s`).
- **Pre-Step 8 7–8B `scripts/ollama_smoke.py` check:** **Not verified.** `mistral:7b` (4.4 GB) pull was aborted during Pre-Step 8 because host download speed (`~1.1–1.6 MB/s`) projected a 45–65 minute download on a machine with ~3.7 GiB free RAM.
- **Live Google OAuth login:** **Not verified** against live Google OAuth endpoints (`GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET` unconfigured in local dev; tested offline via `httpx2.MockTransport` and `joserfc` RS256 ID tokens only).

## 4. Decisions
- Logged all Pre-Step 8 and Step 8 architectural choices in `DECISIONS.md`:
  - Graceful over-quota quarantine skip (`AddCounts.quarantine_dropped`), `MAX_JUDGE_CALLS_PER_ADD = 25` (`AddCounts.judge_skipped`), and write transaction `lock_timeout = '5s'` / `idle_in_transaction_session_timeout = '60s'`.
  - `assistant` key read restrictions (`include_unverified=False`, `403 forbidden_by_trust` on non-active reads, preserving `404 not_found` across users) while `app` keys keep access.
  - `Retry-After: 60` on HTTP/MCP `429` responses, `[`/`]` escaping to `(`/`)` in MCP output, `BASE_URL`-derived prod MCP hosts, and `mcp-remote` `--header "Authorization:${AUTH_HEADER}"` snippet fix.
  - `authlib 1.9.10` `httpx2.MockTransport` seam on `create_google_oauth_client(transport=...)` and `(OAuthError, JoseError)` catch returning `401` on invalid state/nonce/claims.
  - `SessionMiddleware` (`cairn_session`, `7d`, `SameSite=lax`, `HttpOnly`, `https_only=(ENV == "prod")`), post-login session/CSRF rotation, `secrets.compare_digest` CSRF verification on all console `POST` routes, and sync thread offload (`anyio.to_thread.run_sync`) for OAuth user upsert.
  - Default `max_trust = "medium"` on both `assistant` and `app` keys created in `/keys` (explained in `keys.html`: keeps instruction-like facts quarantined while allowing ordinary facts to activate cleanly without manual review).
  - Dependency-free autoescaped Jinja2 templates with strict CSP headers (`default-src 'none'`, no JS/CDN) and `resolve_and_store_active_fact(..., existing_memory=...)` for atomic S4 console approve under `acquire_container_lock`.

## 5. Differences from the plan
- `authlib 1.9.10` bundles `httpx2` and `joserfc` instead of `httpx` and `authlib.jose`, requiring `joserfc.errors.JoseError` in `google_oauth_callback` exception handling and `httpx2.MockTransport` instead of `respx` in offline OIDC tests (logged in `DECISIONS.md`).
- Kept the single-route sync design everywhere except `/auth/google/login` and `/auth/google/callback` (which Starlette Authlib requires to be `async def`), delegating SQLAlchemy work in the callback to `anyio.to_thread.run_sync`.
- Defaulted both `assistant` and `app` new console API keys in `keys.html` to `medium` (rather than defaulting `app` to `high`) per user security guidance and documented why inline on `/keys` and in `DECISIONS.md`.

## 6. Commands run and results

### Latest Verification Run (Step 8 Complete — Code & Tests)
- `cd server && unset VIRTUAL_ENV && uv run ruff format app migrations tests scripts`: `45 files left unchanged`
- `uv run ruff check app migrations tests scripts`: `All checks passed!`
- `uv run ruff format --check app migrations tests scripts`: `45 files already formatted`
- `uv run mypy app migrations tests scripts`: `Success: no issues found in 45 source files`
- `uv run pytest -q`: `230 passed in 25.66s` (0 failed, 0 skipped)

### Pre-Step 8 Live Ollama Verification (Against Local Ollama `llama3.2` + `nomic-embed-text`)
- `scripts/ollama_smoke.py` (`EXTRACT_MODEL=llama3.2`):
```text
extract_model=llama3.2
embed_count=1 dim=768
extract_count=2
extract_injected_count=3 extract_injected_is_instruction_true=0 extract_injected_heuristic_true=0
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
- Live 20-fact Ollama `add_memories` timing:
  - Default `OllamaProvider(timeout=60.0)`: failed with `LLMUnavailableError` (`Ollama /api/chat unavailable (ReadTimeout)`) due to CPU `llama3.2` 20-fact extraction exceeding 60s.
  - `OllamaProvider(timeout=240.0)`: `20_fact_elapsed_s=90.22 memories_created=20 active=20 quarantined=0 duplicates=0 dropped=0 judge_skipped=0 truncated=False` (synthetic test rows cleaned afterwards via `truncate_all_tables`).
- Live 7–8B `scripts/ollama_smoke.py`: **not verified** (see Section 3).

## 7. Rules covered
- **T1:** `test_effective_trust_matrix_t1`, `test_add_source_capped_by_key_ceiling_t1`
- **T2:** `test_initial_status_eligibility_t2`, `test_add_eligibility_medium_high_and_instruction_t2_t3`
- **T3:** `test_instruction_heuristic_phrase_catalog_counts_t3`, `test_instruction_heuristic_all_contains_phrases_t3`, `test_instruction_heuristic_all_starts_with_phrases_t3`, `test_instruction_heuristic_benign_facts_t3`, `test_instruction_heuristic_all_phrases_t3`, `test_instruction_heuristic_normalization_t3`, `test_fake_provider_agrees_with_policy_heuristic_t3`, `test_fake_provider_agrees_with_policy_heuristic_multiline_t3`, `test_add_eligibility_medium_high_and_instruction_t2_t3`
- **T4:** `test_search_excludes_quarantined_by_default_and_labels_unverified_t4_t9`, `test_profile_static_dynamic_limits_and_30_day_window_t4`, `test_mcp_quarantined_unverified_separation_and_t4`, `test_assistant_key_quarantine_restrictions_vs_app_key`
- **T5:** `test_quarantined_fact_skips_supersession_and_corroboration_t5`
- **T6:** `test_duplicate_corroborates_without_raising_trust_t6_s2`
- **T7:** `test_console_csrf_required_on_all_posts_and_t7_blocks_api_keys`
- **T8:** `test_can_key_forget_matrix_t8`, `test_forget_memory_ceiling_cross_user_and_events_preserved_t8_t11_s5`, `test_mcp_forget_enforces_key_trust_ceiling_t8`, `test_review_approve_s4_reject_xss_csp_and_console_forget_t8_t11_s5`
- **T9:** `test_search_excludes_quarantined_by_default_and_labels_unverified_t4_t9`, `test_mcp_e2e_lifecycle_and_t9_wrapping`, `test_rest_lifecycle_search_profile_detail_delete_and_t9_t11`
- **T10:** `test_providers_never_log_input_or_output_t10`, `test_key_auth_never_logs_secrets_or_authorization_header_t10`, `test_unexpected_exception_returns_fixed_500_and_sanitizes_uvicorn_logs_t10`, `test_memory_events_never_contain_fact_text_t10`, `test_mcp_provider_and_unexpected_errors_redact_sentinels_t10`, `test_rest_provider_errors_and_redacted_structured_request_logging_t10`
- **T11:** `test_supersession_similarity_threshold_top5_and_scoping_s1_t11`, `test_forget_memory_ceiling_cross_user_and_events_preserved_t8_t11_s5`, `test_search_and_profile_scoped_by_user_and_container_t11`, `test_mcp_multi_user_scoping_t11`, `test_rest_lifecycle_search_profile_detail_delete_and_t9_t11`, `test_review_approve_s4_reject_xss_csp_and_console_forget_t8_t11_s5`
- **S1:** `test_resolve_stops_judging_at_first_duplicate_and_judges_all_otherwise_s1_s2`, `test_supersession_similarity_boundary_080_included_079_excluded_s1`, `test_supersession_similarity_threshold_top5_and_scoping_s1_t11`
- **S2:** `test_duplicate_corroborates_without_raising_trust_t6_s2`, `test_resolve_stops_judging_at_first_duplicate_and_judges_all_otherwise_s1_s2`
- **S3:** `test_contradiction_supersedes_equal_or_higher_and_quarantines_lower_s3`, `test_multi_candidate_contradiction_s3`
- **S4:** `test_review_approve_s4_reject_xss_csp_and_console_forget_t8_t11_s5`
- **S5:** `test_forget_memory_ceiling_cross_user_and_events_preserved_t8_t11_s5`, `test_review_approve_s4_reject_xss_csp_and_console_forget_t8_t11_s5`

## 8. Open questions
- Should `LLM_TIMEOUT_SECONDS` (default `60.0` in `server/app/config.py`) be documented or raised when CPU-only Ollama runs large multi-paragraph extractions, given a 20-fact `llama3.2` batch took `90.22s` on this host?
- Should a 7–8B extraction model (`EXTRACT_MODEL=mistral:7b` or `qwen2.5:7b`) still be pulled and tested with `scripts/ollama_smoke.py` on a higher-RAM/faster-network host before final release?

## 9. Next step
Step 9 — Docs and final audit
