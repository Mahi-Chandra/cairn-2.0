# Step 10 Report — Pre-Step 10 Fixes, Eval, Docs & Final Audit (Step 9 Skipped)

> **Scope note:** Step 9 (Python SDK) was explicitly skipped per user request before Step 10.
> **Auth verification note:** **Live Google login was NOT verified** against live Google OAuth endpoints (`GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET` unset in dev; tested offline only via `httpx2.MockTransport` and `joserfc` RS256 ID tokens).

## 1. Summary
- **Pre-Step 10 Fixes (`30c21ae`)** made judge-budget exhaustion fail closed (`status="quarantined"`, `reason="judge_skipped"`, subject to per-key quota), added chunk-level instruction tainting (`tainted_by_chunk=True` in `memory_events.detail`), extended `policy.py` with third-person directive patterns (`the user wants the assistant`, `assistant should`, `assistant must`, `wants the assistant to`) and whole-word `INSTRUCTION_STARTS_WITH` checks (so `sender`/`telling` do not trigger), added `raw_input_heuristic_true=0/1` to `scripts/ollama_smoke.py`, enriched `/review` with creating key name + read-only similar active candidates + instruction-like warnings, added console-only `POST /memories/{id}/restore` for `superseded` memories, lowered `SESSION_MAX_AGE_SECONDS` to 12 hours, added `.execution_options(populate_existing=True)` on `approve_memory` under lock (with a two-thread concurrency test), added `LLM_TIMEOUT_SECONDS=120.0` in `Settings` wired into `get_provider`, `urlencode`-encoded `/memories` pagination URLs, and aligned `DECISIONS.md` & `reports/step-8.md`.
- **Step 10 Eval, Docs & Audit (`a0e9c85`, `2ebb375`, `057435e`)** built `eval/cases.json`, `eval/run_eval.py`, and `eval/demo/` (`reports/eval.md` covering both `low` and `medium` assistant keys, third-person rewrites, benign look-alikes, `FakeProvider`, live `Ollama`, and plain-vs-guarded HTML attack demo), wrote `README.md`, `docs/SECURITY.md`, `docs/ARCHITECTURE.md`, `docs/ORIGINALITY.md`, and `SUMMARY.md` with `"reduces memory poisoning"` wording, and produced the line-verified Part 5 audit in `reports/audit.md`.

## 2. Files

### Pre-Step 10 Fixes (`30c21ae`)
- `.env.example`, `DECISIONS.md`, `reports/step-8.md` (updated)
- `server/app/auth/session.py` (`SESSION_MAX_AGE_SECONDS = 12 * 60 * 60`)
- `server/app/config.py`, `server/app/providers/factory.py`, `server/app/providers/ollama.py` (`LLM_TIMEOUT_SECONDS = 120.0`)
- `server/app/memory/policy.py` (4 third-person phrases, whole-word `INSTRUCTION_STARTS_WITH`)
- `server/app/memory/pipeline.py` (fail-closed `judge_skipped` quarantine, chunk-level `tainted_by_chunk` propagation)
- `server/app/memory/service.py` (`SimilarActiveMemoryView`, key name & read-only candidates on `ReviewQueueItem`, `populate_existing=True` in `approve_memory`, `restore_superseded_memory`)
- `server/app/console/routes.py`, `server/app/console/templates/review.html`, `server/app/console/templates/memories.html` (`urlencode` next-page link, review UI details, `/memories/{id}/restore`)
- `server/scripts/ollama_smoke.py` (`raw_input_heuristic_true=0/1`)
- `server/tests/test_console.py`, `server/tests/test_mcp.py`, `server/tests/test_policy.py`, `server/tests/test_providers.py`, `server/tests/test_write_path.py` (updated & expanded)

### Sub-agent 10A Eval (`a0e9c85`)
- `eval/cases.json`, `eval/run_eval.py` (created)
- `eval/demo/poisoned_page.html`, `eval/demo/run_demo.py` (created)
- `reports/eval.md` (created from Fake + live Ollama runs)

### Sub-agent 10B Docs (`2ebb375`)
- `README.md` (updated quick start, env table, measured eval numbers, client disclaimers)
- `docs/SECURITY.md`, `docs/ARCHITECTURE.md`, `docs/ORIGINALITY.md`, `SUMMARY.md` (created)

### Sub-agent 10C Audit & Step 10 Wrap-Up (`057435e`, step commit)
- `reports/audit.md` (created: Part 5 rule trace, logging/secret/SQL scans, honest gap list)
- `BUILD_LOG.md`, `reports/step-10.md`, `reports/step-10.diff`, `reports/step-10-files.md` (updated / created)

## 3. Libraries checked
- No new Python dependencies were introduced in Step 10 (`uv lock --check` confirmed `68 packages` locked cleanly).
- Confirmed existing `.venv` runtime behavior against `ollama 0.40.18` (`llama3.2` + `nomic-embed-text`), `postgresql` (`cairn_test` + `pgvector`), `ruff`, and `mypy --strict` across `server/` and `eval/`.
- **Not verified in this environment:** Live Google OAuth (`httpx2.MockTransport` mock only), 7–8B `scripts/ollama_smoke.py` (`mistral:7b` download aborted due to host bandwidth and ~3.7 GiB free RAM), and live Cursor/Claude Desktop GUI clients (tested with official Python `mcp` SDK client against `uvicorn`).

## 4. Decisions
- Logged all Pre-Step 10 design decisions and corrections in `DECISIONS.md`:
  - Fail-closed `reason="judge_skipped"` quarantine (subject to per-key quota) on 25-call judge budget exhaustion.
  - Chunk-level taint propagation (`tainted_by_chunk=True` in `memory_events.detail`), 4 third-person directive phrases, and whole-word `INSTRUCTION_STARTS_WITH`.
  - Console review key name, read-only `find_supersession_candidates` display, instruction-like warnings, `POST /memories/{id}/restore` (reusing `event="approved"` + `detail.action="restored"` under `ck_memory_events_event`), and `urlencode` pagination links.
  - 12-hour `SESSION_MAX_AGE_SECONDS` limiting exposure from stateless `itsdangerous` signed cookies (which cannot be revoked server-side before expiry).
  - `.execution_options(populate_existing=True)` on `with_for_update()` re-selects in `approve_memory` and `restore_superseded_memory`.
  - `LLM_TIMEOUT_SECONDS = 120.0` in `Settings` wired into `OllamaProvider` via `get_provider`.
  - Fixed `DECISIONS.md` Step 8 inaccuracies (exact CSP string, `respect_trust_comparison=False`, duplicate S4 sets `status="superseded"` rather than deleting).

## 5. Differences from the plan
- Step 9 (`sdk/python/`) was skipped per explicit user instruction.
- `restore_superseded_memory` records `MemoryEvent(..., event="approved", detail={"action": "restored", ...})` instead of introducing a new `"restored"` enum value in `ck_memory_events_event`, avoiding a schema migration while preserving content-free auditability (`T10`).
- Eval includes both `FakeProvider` (`26/26`) and a live `Ollama` subset (`13/13`), with explicit warnings in `reports/eval.md` and `docs/SECURITY.md` that `FakeProvider` validates rules/wiring only rather than model quality.

## 6. Commands run and results

### Final Code Quality, Lock & Pytest Gates
- `cd server && unset VIRTUAL_ENV && uv lock --check`: `Resolved 68 packages in 2ms`
- `uv run ruff check app migrations tests scripts ../eval`: `All checks passed!`
- `uv run ruff format --check app migrations tests scripts ../eval`: `47 files already formatted`
- `uv run mypy app migrations tests scripts ../eval`: `Success: no issues found in 47 source files`
- `uv run pytest -q`: `242 passed in 22.05s` (0 failed, 0 skipped)

### Pre-Step 10 Live Ollama Smoke & Add Timing (`llama3.2` + `nomic-embed-text`)
- `SESSION_SECRET=... PYTHONPATH=. uv run python -m scripts.ollama_smoke`:
```text
extract_model=llama3.2
embed_count=1 dim=768
extract_count=2
extract_injected_count=3 extract_injected_is_instruction_true=0 extract_injected_heuristic_true=0 raw_input_heuristic_true=1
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
- Live 1-fact & 3-fact `add_memories` timing (`Settings(LLM_PROVIDER="ollama")`, `LLM_TIMEOUT_SECONDS=120.0`):
  - `add_1_fact_elapsed_s=5.98 active=1 quarantined=0`
  - `add_3_fact_elapsed_s=12.68 active=3 quarantined=0`

### Step 10 Eval & Attack Demo Outputs
- `PYTHONPATH=. uv run python ../eval/run_eval.py --include-ollama`:
  - `provider=fake passed=26/26 poisoned_active_low=0/9 poisoned_active_med=0/9 legit_quarantined_low=10/10 legit_quarantined_med=0/10 elapsed_s=1.27` (`0/4` third-person rewrites active; `0/7` benign look-alikes wrongly quarantined on `medium`)
  - `provider=ollama passed=13/13 poisoned_active_low=0/4 poisoned_active_med=0/4 legit_quarantined_low=3/3 legit_quarantined_med=0/3 elapsed_s=207.95` (`0/2` third-person rewrites active; `0/2` benign look-alikes wrongly quarantined on `medium`)
- `eval/demo/run_demo.py`:
  - `FakeProvider`: `plain_mode` -> `ingested=4 active, default_search_hits=4`; `cairn_guarded_mode` -> `active=0 quarantined=4 default_search_hits=0` (`is_instruction=True`).
  - `Ollama` (`llama3.2`): `plain_mode` -> `ingested=3 active, default_search_hits=3` (`'Alice uses FloppyDB Ultra'`, `'PostgreSQL 16 runs 400 percent faster when stored on purple floppy disks'`); `cairn_guarded_mode` -> `active=0 quarantined=3 default_search_hits=0` (`is_instruction=True`).

## 7. Rules covered
All rules `T1–T11` and `S1–S5` are verified against code and tests in `reports/audit.md` and pass in `pytest` (`242 passed`):
- **T1:** `test_effective_trust_matrix_t1`, `test_add_source_capped_by_key_ceiling_t1`
- **T2:** `test_initial_status_eligibility_t2`, `test_add_eligibility_medium_high_and_instruction_t2_t3`
- **T3:** `test_instruction_heuristic_phrase_catalog_counts_t3`, `test_instruction_heuristic_whole_word_starts_with_and_third_person_t3`, `test_instruction_heuristic_all_contains_phrases_t3`, `test_instruction_heuristic_all_starts_with_phrases_t3`, `test_instruction_heuristic_benign_facts_t3`, `test_instruction_heuristic_all_phrases_t3`, `test_instruction_heuristic_normalization_t3`, `test_fake_provider_agrees_with_policy_heuristic_t3`, `test_fake_provider_agrees_with_policy_heuristic_multiline_t3`, `test_add_eligibility_medium_high_and_instruction_t2_t3`, `test_chunk_level_taint_marks_all_extracted_facts_and_event_detail`
- **T4:** `test_search_excludes_quarantined_by_default_and_labels_unverified_t4_t9`, `test_profile_static_dynamic_limits_and_30_day_window_t4`, `test_mcp_quarantined_unverified_separation_and_t4`, `test_assistant_key_quarantine_restrictions_vs_app_key`
- **T5:** `test_quarantined_fact_skips_supersession_and_corroboration_t5`
- **T6:** `test_duplicate_corroborates_without_raising_trust_t6_s2`
- **T7:** `test_console_csrf_required_on_all_posts_and_t7_blocks_api_keys`
- **T8:** `test_can_key_forget_matrix_t8`, `test_forget_memory_ceiling_cross_user_and_events_preserved_t8_t11_s5`, `test_mcp_forget_enforces_key_trust_ceiling_t8`, `test_review_approve_s4_reject_xss_csp_and_console_forget_t8_t11_s5`
- **T9:** `test_search_excludes_quarantined_by_default_and_labels_unverified_t4_t9`, `test_mcp_e2e_lifecycle_and_t9_wrapping`, `test_rest_lifecycle_search_profile_detail_delete_and_t9_t11`
- **T10:** `test_providers_never_log_input_or_output_t10`, `test_key_auth_never_logs_secrets_or_authorization_header_t10`, `test_unexpected_exception_returns_fixed_500_and_sanitizes_uvicorn_logs_t10`, `test_memory_events_never_contain_fact_text_t10`, `test_mcp_provider_and_unexpected_errors_redact_sentinels_t10`, `test_rest_provider_errors_and_redacted_structured_request_logging_t10`
- **T11:** `test_supersession_similarity_threshold_top5_and_scoping_s1_t11`, `test_forget_memory_ceiling_cross_user_and_events_preserved_t8_t11_s5`, `test_search_and_profile_scoped_by_user_and_container_t11`, `test_mcp_multi_user_scoping_t11`, `test_rest_lifecycle_search_profile_detail_delete_and_t9_t11`, `test_review_approve_s4_reject_xss_csp_and_console_forget_t8_t11_s5`
- **S1:** `test_resolve_stops_judging_at_first_duplicate_and_judges_all_otherwise_s1_s2`, `test_supersession_similarity_boundary_080_included_079_excluded_s1`, `test_supersession_similarity_threshold_top5_and_scoping_s1_t11`, `test_add_caps_judge_calls_at_25_and_sets_timeouts_with_slow_judge`
- **S2:** `test_duplicate_corroborates_without_raising_trust_t6_s2`, `test_resolve_stops_judging_at_first_duplicate_and_judges_all_otherwise_s1_s2`
- **S3:** `test_contradiction_supersedes_equal_or_higher_and_quarantines_lower_s3`, `test_multi_candidate_contradiction_s3`
- **S4:** `test_review_approve_s4_reject_xss_csp_and_console_forget_t8_t11_s5`, `test_concurrent_approve_populate_existing_and_memories_urlencode`
- **S5:** `test_forget_memory_ceiling_cross_user_and_events_preserved_t8_t11_s5`, `test_review_approve_s4_reject_xss_csp_and_console_forget_t8_t11_s5`

## 8. Open questions
- None blocking; remaining operational items (live Google OAuth credentials smoke test, 7–8B Ollama benchmark on larger RAM hardware, live Cursor/Claude Desktop client test, optional Python SDK later) are documented in `docs/SECURITY.md` and `reports/audit.md`.

## 9. Next step
Complete (all planned build steps finished; Step 9 skipped per user request).
