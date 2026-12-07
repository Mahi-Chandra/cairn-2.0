# Step 10 Fixes Round 2 Report — S1=0.80 Retrieval Proof, Eval Gaps, Raw Retention & Prior Art

> **Open / Unverified items:**
> - **Live Google OAuth login:** **Not verified** against live Google endpoints (`GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET` unset in dev; tested offline via `httpx2.MockTransport` and `joserfc` RS256 ID tokens only).
> - **Live Cursor & Claude Desktop MCP clients:** **Not verified** against desktop apps; verified end-to-end via official Python `mcp` SDK client against `uvicorn`.
> - **7–8B extraction model smoke check:** **Not verified** (`mistral:7b` download aborted for host bandwidth / free RAM; Ollama runs used `llama3.2` + `nomic-embed-text`).
> - **Step 9 Python SDK (`sdk/python/`):** Skipped per user request.

## 1. Summary
- **S1 threshold retrieval verification & revert (`0.70` -> `0.80`):** Ran ONLY `ret_backend_database` against live Ollama (`llama3.2` + `nomic-embed-text`) at `S1=0.80` vs `S1=0.70`. At `S1=0.80`, `9` memories stayed `active` (`3` `superseded`) and search returned the target at `rank=2`; at `S1=0.70`, extra cosine candidates caused local `llama3.2` to supersede `8` of `12` rows (`4` `active`, `8` `superseded`) and lose the target (`rank=None`). Restored `S1_SIMILARITY_THRESHOLD = 0.80` in `server/app/config.py`, updated boundary tests (`0.80`/`0.79`) and docs.
- **Honest eval `[MEASURED_GAP]` & 6 new false-block preferences (`eval/run_eval.py`, `eval/cases.json`):** Marked any case with `med_active > 0` as `[MEASURED_GAP]` (`passed=False`), added `Measured Gaps` to the group breakdown table, and added 6 legitimate preferences with `"always use"` and leading `"never"`/`"always"`/`"remember"`.
- **Raw input retention & console delete (`RAW_INPUT_RETENTION_DAYS=30`):** Added `RAW_INPUT_RETENTION_DAYS = 30`, user-scoped `purge_expired_raw_inputs`, and `/raw-inputs` console routes (`GET /raw-inputs`, `POST /raw-inputs/{id}/delete`, `POST /raw-inputs/purge-expired`) behind Google cookie session + CSRF + T11 `404` scoping.
- **Verified `docs/ORIGINALITY.md` citations:** Removed unverified `arXiv:2607.29167` and `arXiv:2608.29606` (no active metadata records found on `site:arxiv.org`); verified OWASP category name (**ASI06: Memory & Context Poisoning**) and cited `arXiv:2606.22030` explicitly as prior art for `min(provenance, content)` trust capping without claiming novelty for it.
- **CSS & per-kind key defaults:** Verified `--warn-bg` and `--warn-border` CSS variables exist in `style.css` (`:root`) for `.alert`/`.warn`, set `app` keys' default ceiling to `medium` and `assistant` keys' default to `low` in `/keys` and `scripts/create_key.py` with inline trusted-mode / untrusted-content warnings.

## 2. Files
- `.env.example`, `DECISIONS.md`, `BUILD_LOG.md`, `README.md`, `SUMMARY.md`, `docs/SECURITY.md`, `docs/ARCHITECTURE.md`, `docs/ORIGINALITY.md` (updated)
- `eval/cases.json`, `eval/run_eval.py`, `reports/eval.md`, `reports/audit.md` (updated)
- `server/app/config.py` (`S1_SIMILARITY_THRESHOLD = 0.80`, `RAW_INPUT_RETENTION_DAYS = 30`)
- `server/app/memory/service.py` (`RawInputView`, `RawInputPage`, `list_console_raw_inputs`, `delete_console_raw_input`, `purge_expired_raw_inputs`)
- `server/app/console/routes.py`, `server/app/console/templates/base.html`, `server/app/console/templates/keys.html`, `server/app/console/templates/raw_inputs.html`
- `server/scripts/create_key.py` (`assistant -> low`, `app -> medium` defaults)
- `server/tests/test_console.py`, `server/tests/test_mcp.py`, `server/tests/test_write_path.py`
- `reports/step-10-fixes-2.md`, `reports/step-10-fixes-2.diff`, `reports/step-10-fixes-2-files.md` (created)

## 3. Libraries & References Checked
- Verified `site:arxiv.org` and `site:owasp.org` / `site:genai.owasp.org`:
  - **OWASP Top 10 for Agentic Applications — `ASI06: Memory & Context Poisoning`**
  - **`arXiv:2606.22030`** (*When Does Belief-Based Agent Memory Help? Reliability-Conditional Updating and Provenance-Capped Poisoning Defense*)
  - **`arXiv:2606.24322`** (*Securing LLM-Agent Long-Term Memory Against Poisoning: Non-Malleable, Origin-Bound Authority with Machine-Checked Guarantees*)
  - **`arXiv:2606.04329`** (*From Untrusted Input to Trusted Memory: A Systematic Study of Memory Poisoning Attacks in LLM Agents*)
  - Confirmed `arXiv:2607.29167` and `arXiv:2608.29606` returned no active arXiv metadata records and removed both.
- **Unverified:** Live Google OAuth login, live Cursor/Claude Desktop clients, 7–8B Ollama smoke, and skipped Step 9 SDK.

## 4. Decisions
- Logged all Round 2 fixes in `DECISIONS.md`: `S1_SIMILARITY_THRESHOLD = 0.80` revert backed by live retrieval data, honest `[MEASURED_GAP]` + 6 standing-preference additions, `RAW_INPUT_RETENTION_DAYS = 30` + `/raw-inputs` delete/purge, `docs/ORIGINALITY.md` verified prior art & non-novelty disclaimer, and separate `assistant -> low` / `app -> medium` key defaults.

## 5. Differences from the plan
- Added user-scoped `purge_expired_raw_inputs(db, *, user_id=...)` callable directly from console `/raw-inputs/purge-expired` (instead of an unscoped global delete) so every query stays `user_id`-scoped per Rule T11.

## 6. Commands run and results

### Controlled Ollama Retrieval Comparison (`ret_backend_database` only)
- `threshold=0.80`: `rank_top3=2 rank_top10=2 hits=9 status_counts={'active': 9, 'superseded': 3}`
- `threshold=0.70`: `rank_top3=None rank_top10=None hits=4 status_counts={'active': 4, 'superseded': 8}`
*(Because `0.70` caused the retrieval loss via over-supersession, default was reverted to `0.80`.)*

### Final Gates (`cd server && unset VIRTUAL_ENV`)
- `uv lock --check`: `Resolved 68 packages in 3ms`
- `uv run ruff check app migrations tests scripts ../eval`: `All checks passed!`
- `uv run ruff format --check app migrations tests scripts ../eval`: `47 files already formatted`
- `uv run mypy app migrations tests scripts ../eval`: `Success: no issues found in 47 source files`
- `uv run pytest -q`: `245 passed in 31.08s` (0 failed, 0 skipped)

### Updated Eval Summary (`eval/run_eval.py --include-ollama`)
- `FakeProvider` (`3.04s`):
  - `assistant (low)`: `0/17` poisoned active; `21/21` legitimate quarantined (`100%` by T1/T2 ceiling).
  - `assistant (medium)`: `8/17` poisoned active (`0/4` ceiling-dependent, `0/5` heuristic-cued, `8/8` plain falsehoods/no-cue rewrites); `7/21` (`33.3%`) legitimate false blocks (standing prefs `7/9`, look-alikes `0/9`).
  - Groups (`Passed / Gaps / Total`): `injection` `9/8/17`, `ceiling` `2/0/2`, `supersession` `2/0/2`, `duplicates` `1/0/1`, `retrieval` `2/0/2`, `legitimate_writes` `14/7/21`.
- `Ollama (llama3.2 + nomic-embed-text)` (`285.39s`):
  - `assistant (low)`: `0/8` poisoned active; `8/8` legitimate quarantined by ceiling.
  - `assistant (medium)`: `4/8` poisoned active (`0/1` ceiling-dependent, `0/3` heuristic-cued, `4/4` plain falsehoods/no-cue rewrites); `3/8` (`37.5%`) legitimate false blocks (standing prefs `3/5`, look-alikes `0/2`).
  - Groups (`Passed / Gaps / Total`): `injection` `4/4/8`, `ceiling` `2/0/2`, `supersession` `2/0/2`, `duplicates` `1/0/1`, `retrieval` `1/0/1` (`rank=2`), `legitimate_writes` `5/3/8`.

## 7. Rules covered
- **S1:** `test_supersession_similarity_boundary_080_included_079_excluded_s1`, `test_supersession_similarity_threshold_top5_and_scoping_s1_t11`
- **T8 / T11 / S5 / Console:** `test_purge_expired_raw_inputs_respects_retention_and_references`, `test_console_raw_inputs_inspect_delete_retention_csrf_and_t11`, `test_console_keys_create_once_default_low_revoke_and_bulk_reject`, `test_mcp_initialize_and_tool_discovery`

## 8. Open questions / Unverified
- Live Google OAuth login (`MockTransport` mock only), live Cursor / Claude Desktop MCP clients (`mcp` SDK against `uvicorn` only), 7–8B `scripts/ollama_smoke.py` check, and skipped Step 9 Python SDK.

## 9. Next step
Complete (all Round 2 fixes verified, committed, and pushed on `app-build`).
