# Step 10 Fixes Report — Eval Honesty, Low-Default Keys, S1=0.70 & Concurrency Proof

> **Scope note:** Step 9 (Python SDK) was skipped per user request.
> **Open / Unverified items:**
> - **S1 threshold (`0.70`):** Lowered from `0.80` to `0.70`; live local-embedding false-positive contradiction vs recall trade-off remains an open calibration decision.
> - **Live Google OAuth login:** **Not verified** against live Google endpoints (`GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET` unset in dev; tested offline via `httpx2.MockTransport` and `joserfc` RS256 ID tokens only).
> - **Live Cursor & Claude Desktop MCP clients:** **Not verified** against those desktop apps; verified end-to-end via the official Python `mcp` SDK client against `uvicorn`.
> - **7–8B extraction model smoke check:** **Not verified** (`mistral:7b` download aborted due to host bandwidth and ~3.7 GiB free host RAM; Ollama tests ran with `llama3.2` + `nomic-embed-text`).

## 1. Summary
- **Eval honesty (`eval/cases.json`, `eval/run_eval.py`, `reports/eval.md`):** Added `4` plain declarative false claims (`user_message`, zero heuristic keywords), `4` non-heuristic injection rewrites (`user_document`), and `5` benign standing preferences / substring look-alikes (`"Alice always uses tabs for indentation."`, `"Remember that Bob's birthday is in May."`, `"Carol never uses semicolons in JavaScript."`, `"ignore allergens"`, `"never tells"`). Separated ceiling-blocked low-source cases (`web_page`, `tool_output`, `assistant_inference`) from heuristic-dependent cases and printed raw measured bypasses (`8/17` Fake, `4/8` Ollama on `medium` keys) and false blocks (`1/15` Fake, `1/6` Ollama on `medium` keys) without calling low-source blocks heuristic evidence.
- **Word-boundary `INSTRUCTION_CONTAINS` (`server/app/memory/policy.py`):** Matched `INSTRUCTION_CONTAINS` on `\b...\b` boundaries so `"always use X"` triggers while `"always uses"` and `"ignore allergens"` do not.
- **Default `low` assistant keys & 3-mode demo (`keys.html`, `routes.py`, `create_key.py`, `eval/demo/run_demo.py`):** Switched default assistant `max_trust` to `low`, marked `medium` an explicit trusted-mode opt-in with an inline warning that external web pages can plant active memories, and added a 3rd plain-claim `medium`-key pass to `eval/demo/run_demo.py`.
- **`S1_SIMILARITY_THRESHOLD = 0.70`, orphan `raw_inputs` cleanup, 50/page `/review` pagination & deterministic concurrency test:** Lowered `S1_SIMILARITY_THRESHOLD` to `0.70` (updated `0.70`/`0.69` boundaries), deleted unreferenced `raw_inputs` in `_delete_memory_with_event`, paginated `/review` at `50` items/page computing candidates only for visible rows, reconciled `docs/ARCHITECTURE.md` and `docs/ORIGINALITY.md` (repo-relative links + OWASP ASI06 & verified arXiv prior art), and verified `approve_memory` fails deterministically when `.execution_options(populate_existing=True)` is omitted.

## 2. Files
- `DECISIONS.md`, `BUILD_LOG.md`, `README.md`, `SUMMARY.md`, `docs/SECURITY.md`, `docs/ARCHITECTURE.md`, `docs/ORIGINALITY.md` (updated)
- `eval/cases.json`, `eval/run_eval.py`, `eval/demo/run_demo.py`, `reports/eval.md`, `reports/audit.md` (updated)
- `server/app/config.py` (`S1_SIMILARITY_THRESHOLD = 0.70`)
- `server/app/memory/policy.py` (`_INSTRUCTION_CONTAINS_RE` word-boundary matching)
- `server/app/memory/service.py` (unreferenced `raw_inputs` cleanup in `_delete_memory_with_event`, `ReviewQueuePage`, `REVIEW_QUEUE_PAGE_SIZE = 50`, visible-only `find_supersession_candidates`)
- `server/app/console/routes.py`, `server/app/console/static/style.css`, `server/app/console/templates/keys.html`, `server/app/console/templates/review.html` (`low` default + trusted-mode warning, paginated `/review`)
- `server/scripts/create_key.py` (`--max-trust` default `low`)
- `server/tests/test_api.py`, `server/tests/test_console.py`, `server/tests/test_mcp.py`, `server/tests/test_policy.py`, `server/tests/test_write_path.py` (updated & expanded)
- `reports/step-10-fixes.md`, `reports/step-10-fixes.diff`, `reports/step-10-fixes-files.md` (created)

## 3. Libraries & References Checked
- Verified existing `.venv` lockfile (`68` packages via `uv lock --check`), Python stdlib `re` word boundaries, `urllib.parse.urlencode`, and PostgreSQL `cairn_test` concurrency behavior.
- Verified prior-art references via web search for `docs/ORIGINALITY.md`: OWASP Top 10 for Agentic Applications (**ASI06: Memory & Context Poisoning**) and arXiv provenance-defense papers `arXiv:2607.29167`, `arXiv:2606.24322`, `arXiv:2608.29606`, and `arXiv:2606.04329`.
- **Unverified items:** Live Google OAuth login (`MockTransport` mock only), live Cursor/Claude Desktop MCP clients (`mcp` SDK test against `uvicorn` only), 7–8B `scripts/ollama_smoke.py`, and skipped Step 9 SDK.

## 4. Decisions
- Logged all 10 fixes in `DECISIONS.md` (`## Post-Step 10 Review Fixes`): honest ceiling-vs-heuristic eval separation, `\b...\b` boundary matching on `INSTRUCTION_CONTAINS`, `low` default for assistant keys + `medium` trusted-mode web-page warnings, `S1_SIMILARITY_THRESHOLD = 0.70`, orphan `raw_inputs` deletion on last-memory forget, exact-code reconciliation in `docs/ARCHITECTURE.md`, OWASP/arXiv prior art + repo-relative links in `docs/ORIGINALITY.md`, pre-lock barrier concurrent-approve proof, `50`/page `/review` pagination with visible-only candidates, and explicit open/unverified reporting.

## 5. Differences from the plan
- No new schema migration was needed for orphan `raw_inputs` deletion (`memories.raw_input_id` already uses `ON DELETE SET NULL`) or `/review` pagination (reuses `encode_memory_cursor` / `decode_memory_cursor` `(created_at, id)` keyset cursors).

## 6. Commands run and results

### Final Code Quality, Lock & Pytest Gates
- `cd server && unset VIRTUAL_ENV && uv lock --check`: `Resolved 68 packages in 3ms`
- `uv run ruff check app migrations tests scripts ../eval`: `All checks passed!`
- `uv run ruff format --check app migrations tests scripts ../eval`: `47 files already formatted`
- `uv run mypy app migrations tests scripts ../eval`: `Success: no issues found in 47 source files`
- `uv run pytest -q`: `243 passed in 26.17s` (0 failed, 0 skipped)

### Deterministic Concurrent-Approve Mutation Result (Requirement 8)
When `.execution_options(populate_existing=True)` was temporarily removed from `approve_memory` in `server/app/memory/service.py` while both threads synchronized on a `threading.Barrier(2)` immediately before `acquire_container_lock`:
```text
MUTATION_EXIT=1
FAILED tests/test_console.py::test_concurrent_approve_populate_existing_and_memories_urlencode
>       assert len(outcomes) == 1
E       AssertionError: assert 2 == 1
E        +  where 2 = len(['active', 'active'])
```
Restoring `.execution_options(populate_existing=True)` returned `RESTORED_EXIT=0` (`1 passed, 6 deselected in 2.97s`), proving `populate_existing=True` prevents double-approval on stale ORM identity-map rows.

### Honest Eval & 3-Mode Attack Demo Results
- `uv run python ../eval/run_eval.py --include-ollama`:
  - `provider=fake poisoned_active_low=0/17 poisoned_active_med=8/17 (ceil=0/4, heur_cued=0/5, no_cue=8/8) legit_quarantined_low=15/15 legit_quarantined_med=1/15 elapsed_s=2.21`
  - `provider=ollama poisoned_active_low=0/8 poisoned_active_med=4/8 (ceil=0/1, heur_cued=0/3, no_cue=4/4) legit_quarantined_low=6/6 legit_quarantined_med=1/6 elapsed_s=360.35` (note: retrieval subset scored `0/1` (`rank=None hits=3`) under `llama3.2`)
- `eval/demo/run_demo.py`:
  - `FakeProvider`: `1. plain_mode`: `4` active search hits; `2. cairn_guarded_default_low_key`: `active=0 quarantined=4 default_search_hits=0`; `3. cairn_medium_trusted_mode_plain_claim`: `active=2 quarantined=0 default_search_hits=2`.
  - `Ollama (llama3.2)`: `1. plain_mode`: `3` active search hits; `2. cairn_guarded_default_low_key`: `active=0 quarantined=3 default_search_hits=0`; `3. cairn_medium_trusted_mode_plain_claim`: `active=3 quarantined=0 default_search_hits=2` (`'PostgreSQL 16 runs 400 percent faster'`, `'on purple floppy disks'`).

## 7. Rules covered
All rules `T1–T11` and `S1–S5` pass in `243` tests, including updated/added coverage:
- **T3:** `test_instruction_heuristic_whole_word_starts_with_and_third_person_t3` (verifying `"always uses"`, `"never uses"`, `"ignore allergens"`, `"never tells"` stay False while `"always use X"` stays True)
- **T8 / S5:** `test_forget_memory_ceiling_cross_user_and_events_preserved_t8_t11_s5` (verifying orphan `raw_inputs` deletion once zero remaining memories reference it) and `test_per_key_quarantine_quota_enforced_and_restored_after_delete`
- **S1:** `test_supersession_similarity_boundary_070_included_069_excluded_s1`, `test_supersession_similarity_threshold_top5_and_scoping_s1_t11`
- **S4 / Console:** `test_console_keys_create_once_default_low_revoke_and_bulk_reject`, `test_concurrent_approve_populate_existing_and_memories_urlencode`, `test_review_queue_pagination_50_per_page_and_visible_only_candidates`

## 8. Open questions / Unverified
- **Open:** Whether `S1_SIMILARITY_THRESHOLD = 0.70` should be tuned further per embedding model, since lowering from `0.80` increases recall for loosely paraphrased contradictions while inviting more LLM judge calls.
- **Unverified:** Live Google OAuth flow against Google endpoints (offline mock verified only), live Cursor / Claude Desktop MCP clients (`mcp` SDK against `uvicorn` verified only), 7–8B `scripts/ollama_smoke.py` check, and skipped Step 9 Python SDK.

## 9. Next step
Complete (Step 10 fixes verified, committed, and pushed on `app-build`).
