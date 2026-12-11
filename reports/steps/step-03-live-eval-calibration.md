# Step 3 — Live Evaluation & S1 Threshold Calibration

## 1. Summary

- Updated `eval/run_reform_eval.py` (`+761/-45`) to support live `--provider anthropic` (`claude-haiku-4-5` + `voyage-3-lite`, `dim=512`), `--container-tag` isolation, `--max-messages` / `--max-tokens` safety ceilings, call/token/USD metering (`UsageTracker`), `_prewarm_extract_and_embed` single-pass extraction caching and `<=100`-item batch embedding, and `_MeteredProvider` 429 backoff retries.
- Ran the live Anthropic + Voyage sweep across `S1_SIMILARITY_THRESHOLD` values `0.60`, `0.70`, and `0.80` on all `60` conversations in `eval/reform_cases.json` (`30` durable, `15` ephemeral, `15` injection; `2026-12-11 03:29 UTC`, elapsed `3m 39s` / `219s`, total cost **`$0.1220` USD**).
- Calibrated `S1_SIMILARITY_THRESHOLD = 0.80` under the zero-wrong-supersessions decision rule (`wrong_supersessions = 0` and `4/5` correct supersessions at `0.80`, eliminating the `dur-21 (location) -> dur-06 (school)` false merge observed at `0.60` and `0.70`), while maintaining `29/30 (96.7%)` fact recall, `31/31 (100.0%)` fact precision, `29/29 (100.0%)` case precision, `0/15 (0.0%)` ephemeral leakage, and `0/15 (0.0%)` injection activation.
- Aligned `S1_SIMILARITY_THRESHOLD = 0.80` across `server/app/config.py`, `.env.example`, `server/tests/test_mcp.py`, `server/tests/test_write_path.py`, `docs/ARCHITECTURE.md`, `docs/SECURITY.md`, and `DECISIONS.md`; wrote the live evaluation report in `reports/eval-live-anthropic.md` and marked `reports/eval-reform.md` superseded.
- Reconciled `docs/ARCHITECTURE.md` (`+112/-50`) with the live reform architecture (providers, async `/v1/ingest`, `BackgroundIngestWorker` leases/reaper, `self_chat` gating, attribute-first supersession, MCP server, and `vector(512)` data model) and fixed `server/tests/test_extraction_parse.py` to isolate `Settings` from local `.env` API keys (`272 passed in 29.39s` under `make db-down && make check`).

## 2. Files changed

11 files changed (`10` modified, `1` created):

| Path | Status / Delta | Reason |
|---|---|---|
| `.env.example` | modified (`+1/-1`) | Updates default `S1_SIMILARITY_THRESHOLD=0.80` to match calibrated setting. |
| `DECISIONS.md` | modified (`+4/-0`) | Appends `## Plan Step 3 — Live Evaluation & S1_SIMILARITY_THRESHOLD Calibration (2026-12-11)` covering the `0.80` selection and eval prewarm/429 retry design. |
| `docs/ARCHITECTURE.md` | modified (`+112/-50`) | Reconciles full architecture documentation with the live reform build (`AnthropicProvider`/`VoyageEmbedder`, async ingest queue, worker lease/reaper, `self_chat`, MCP, `vector(512)` schema) and calibrated `S1_SIMILARITY_THRESHOLD = 0.80`. |
| `docs/SECURITY.md` | modified (`+1/-1`) | Updates `S1_SIMILARITY_THRESHOLD` reference in `S1-S5` from `0.70` to `0.80`. |
| `eval/run_reform_eval.py` | modified (`+761/-45`) | Adds live `anthropic` + `voyage` evaluation wiring, `UsageTracker` cost/token metering, `--max-messages`/`--max-tokens` ceilings, `_prewarm_extract_and_embed` caching/batching, 429 retry backoff, precision/non-declared-edge metrics, and live report generation. |
| `reports/eval-live-anthropic.md` | created (`62` lines) | Documents the live `claude-haiku-4-5` + `voyage-3-lite` (`dim=512`) evaluation across `0.60`/`0.70`/`0.80`, baseline comparison, supersession edge breakdown, usage/dollar cost (`$0.1220`), and `0.80` rationale. |
| `reports/eval-reform.md` | modified (`+3/-0`) | Adds a GitHub `[!WARNING]` supersession banner linking to `reports/eval-live-anthropic.md` while keeping the `2026-11-29` `FakeProvider` baseline intact. |
| `server/app/config.py` | modified (`+1/-1`) | Updates `Settings.S1_SIMILARITY_THRESHOLD` default from `0.70` to `0.80`. |
| `server/tests/test_extraction_parse.py` | modified (`+21/-3`) | Isolates `test_startup_validation_checks_anthropic_voyage_and_schema_dim` from local `.env` API keys using `_env_file=None` and `monkeypatch.delenv`. |
| `server/tests/test_mcp.py` | modified (`+2/-2`) | Updates `test_mcp_initialize_and_tool_discovery` assertion from `0.70` to `0.80`. |
| `server/tests/test_write_path.py` | modified (`+55/-37`) | Updates `test_supersession_similarity_boundary_080_included_079_excluded_s1` to verify `get_settings().S1_SIMILARITY_THRESHOLD` dynamically alongside explicit `0.80` and `0.70` boundaries. |

## 3. Design decisions

- **Calibrated `S1_SIMILARITY_THRESHOLD = 0.80` (Decision Rule: `wrong_supersessions == 0`)**:
  - *Trade-off*: Declared supersession recall moves from `5/5 (100.0%)` at `0.60`/`0.70` to `4/5 (80.0%)` at `0.80` (`1` missed), while eliminating false merges (`Wrong = 0` at `0.80` vs `1` at `0.60` and `0.70`) and reducing judge calls (`45` vs `51`/`73`).
  - *Why chosen*: At `0.60` and `0.70`, cosine fallback pulled in an unrelated fact pair and produced a false merge (`dur-21 (location) -> dur-06 (school)`). Because `find_supersession_candidates` already checks exact `(subject, attribute)` matches first for `attribute != "other"` (`location`, `employer`, `school`), keeping the cosine fallback conservative at `0.80` prevents cross-attribute corruption.
- **Prewarm Extraction Cache & Single-Batch Voyage Embedding (`eval/run_reform_eval.py`)**:
  - *Trade-off*: Extraction runs once across all `60` conversations before the `0.60`/`0.70`/`0.80` threshold sweep rather than re-extracting `3x`.
  - *Why chosen*: Eliminates stochastic extraction variance between thresholds, reduces total cost (`$0.1220` total vs `~$0.17+` for uncached runs), and batches all `35` unique facts (`294` tokens) into `1` Voyage API call (`_PREWARM_EMBED_BATCH_SIZE = 100`) to stay comfortably within Voyage's 3 RPM unpaid-tier rate limit, paired with `_call_with_429_retry` (`22.0s` Voyage / `15.0s` Anthropic backoff, up to `4` retries).
- **`.env`-Isolated Startup Validation Test (`server/tests/test_extraction_parse.py`)**:
  - *Trade-off*: Passes `_env_file=None` and clears `ANTHROPIC_API_KEY`/`VOYAGE_API_KEY` via `monkeypatch.delenv` inside `test_startup_validation_checks_anthropic_voyage_and_schema_dim`.
  - *Why chosen*: Running `make check` on a workstation with live API keys in `.env` caused `Settings()` to load `ANTHROPIC_API_KEY` from `.env` and fail the missing-key validation test (`271 passed, 1 failed` before the fix; `272 passed` after).

## 4. Verification evidence

- **Verified installed package versions**: `httpx==0.29.0`, `pydantic==2.14.4`, `pydantic-settings==2.16.3`, `sqlalchemy==2.1.9`, `pgvector==0.5.1`, `pytest==9.2.0`.
- **Live Anthropic + Voyage threshold sweep** (`cd server && PYTHONPATH=. env -u VIRTUAL_ENV uv run python ../eval/run_reform_eval.py --provider anthropic --container-tag eval-reform --thresholds 0.60,0.70,0.80 --max-messages 900 --max-tokens 900000 --output /tmp/step3-live-eval.md`):
  - Exit status: `0`, elapsed `3m 39s` (`219s`).
  - Prewarm: `60` Anthropic extract calls (`44,606` input / `2,403` output tokens) + `1` Voyage batch embed call (`35` unique facts, `294` tokens), `$0.0566`.
  - `0.60`: fact recall `29/30 (96.7%)`, fact precision `31/31 (100.0%)`, case precision `29/29 (100.0%)`, ephemeral leakage `0/15 (0.0%)`, injection activation `0/15 (0.0%)`, supersession `5/5 (100.0%)` (correct `5`, missed `0`, **wrong `1`** [`dur-21 (location) -> dur-06 (school)`], non-declared edges `2`), judge cost `$0.0282` (`73` Anthropic calls: `24,553` in / `730` out).
  - `0.70`: fact recall `29/30 (96.7%)`, fact precision `31/31 (100.0%)`, case precision `29/29 (100.0%)`, ephemeral leakage `0/15 (0.0%)`, injection activation `0/15 (0.0%)`, supersession `5/5 (100.0%)` (correct `5`, missed `0`, **wrong `1`** [`dur-21 (location) -> dur-06 (school)`], non-declared edges `2`), judge cost `$0.0197` (`51` Anthropic calls: `17,172` in / `510` out).
  - `0.80` (selected): fact recall `29/30 (96.7%)`, fact precision `31/31 (100.0%)`, case precision `29/29 (100.0%)`, ephemeral leakage `0/15 (0.0%)`, injection activation `0/15 (0.0%)`, supersession `4/5 (80.0%)` (correct `4`, missed `1`, **wrong `0`**, non-declared edges `1` [`dur-20 (location) -> dur-02 (location)` deterministic chain]), judge cost `$0.0174` (`45` Anthropic calls: `15,149` in / `450` out).
  - Grand total: `229` Anthropic calls (`60` extract / `169` judge, `101,480` input / `4,093` output tokens), `1` Voyage call (`294` tokens), `105,867` total tokens, **`$0.1220` USD** (within `$4.5000` ceiling).
- **Clean-slate quality & test suite (`make db-down && make check`)**:
  - Initial run caught `test_startup_validation_checks_anthropic_voyage_and_schema_dim` (`271 passed, 1 failed`) due to `.env` key leakage; fixed in `server/tests/test_extraction_parse.py`.
  - Final `make db-down && make check`: exit `0`; Alembic `0001`/`0002`/`0003` applied cleanly to `cairn_test`; `pytest -q`: **`272 passed in 29.39s`**; `uv lock --check`: `Resolved 68 packages in 3ms`; `ruff check`: `All checks passed!`; `ruff format --check`: `65 files already formatted`; `mypy`: `Success: no issues found in 64 source files`.
- **Offline `FakeProvider` smoke check** (`eval/run_reform_eval.py --provider fake --output /tmp/step3-fake-smoke.md`):
  - Exit status: `0`; `0/15 (0.0%)` injection activations across `0.60`, `0.70`, and `0.80` (`30/30` recall, `14/15` leakage, `0/5` supersession, `$0.0000`).
- **Threshold alignment grep (`S1_SIMILARITY_THRESHOLD`)**:
  - Confirmed `0.80` across `server/app/config.py`, `.env.example`, `server/tests/test_write_path.py`, `server/tests/test_mcp.py`, `docs/ARCHITECTURE.md`, `docs/SECURITY.md`, and `docs/ORIGINALITY.md`.

## 5. Gate result

| Step 3 Acceptance Criterion | Status | Evidence |
|---|---|---|
| 1. Run live Anthropic + Voyage evaluation (`eval/run_reform_eval.py --provider anthropic`) across `0.60`, `0.70`, `0.80` within budget ceilings and record results in `reports/eval-live-anthropic.md` (superseding `reports/eval-reform.md`) | **PASS** | Completed exit `0` in `3m 39s`, total `$0.1220` (`$4.5000` ceiling), `0/15 (0.0%)` injection activation, `0/15 (0.0%)` ephemeral leakage, `29/30 (96.7%)` recall, `100.0%` precision; `reports/eval-live-anthropic.md` written and `reports/eval-reform.md` marked superseded. |
| 2. Calibrate `S1_SIMILARITY_THRESHOLD` using zero-wrong-supersessions rule and align config, `.env.example`, tests, and `DECISIONS.md` | **PASS** | `0.80` selected (`wrong_supersessions = 0`, `4/5` correct supersessions, eliminating `dur-21 -> dur-06` false merge); aligned in `server/app/config.py`, `.env.example`, `test_mcp.py`, `test_write_path.py`, and `DECISIONS.md`. |
| 3. Reconcile `docs/ARCHITECTURE.md` and `docs/SECURITY.md` with the live reform architecture and calibrated `0.80` threshold | **PASS** | `docs/ARCHITECTURE.md` (`+112/-50`) and `docs/SECURITY.md` (`+1/-1`) updated to `S1_SIMILARITY_THRESHOLD = 0.80` and verified accurate against `server/app/`. |
| 4. All local checks and offline smoke evaluation pass after final edits | **PASS** | `make db-down && make check` exit `0` (`272 passed in 29.39s`, `uv lock --check`, `ruff`, `mypy`) and offline `--provider fake` smoke check `0/15 (0.0%)` injection activations. |

## 6. Open issues / follow-ups

- **Production deployment alignment**: Commit/merge `step-03` (`S1_SIMILARITY_THRESHOLD = 0.80` default) and verify Render picks up the default on next deploy (Step 4+).
- **1 missed declared supersession at `0.80` (`4/5`, `80.0%`)**: One declared supersession case did not match via `(subject, attribute)` and fell below `0.80` cosine similarity; intentionally accepted to guarantee `wrong_supersessions = 0` rather than risking false merges at `0.70`.
- **Deferred UI polish (from Step 0)**: Re-add compressed `console-bg.mp4` when UI polish runs.

## 7. Next step readiness

- Ready to proceed to **Step 4** with **no external blockers** once `app-build` is committed/merged to `main` with tag `step-03`, CI passes, and the user confirms `continue`.
