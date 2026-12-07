# Step 4 Report: Write Path

## 1. Summary

Completed the Pre-Step 4 hardening fixes (`hide_parameters=True` on all SQLAlchemy engines, catch-all 500 `internal_error` handler + `uvicorn.error` log filter, expanded `normalize_policy_text` for leading symbols/numbering and punctuation runs, and preserving existing loggers in Alembic `env.py`) and implemented the complete memory write and forget path (`app/memory/schemas.py`, `app/memory/pipeline.py`, `app/memory/service.py`) along with deterministic PostgreSQL/pgvector integration tests (`tests/test_write_path.py`).

## 2. Files

### Pre-Step 4 Fixes (`aa6902a`)
- Modified `server/app/db.py`
- Modified `server/migrations/env.py`
- Modified `server/tests/conftest.py`
- Modified `server/tests/test_schema.py`
- Modified `server/app/errors.py`
- Modified `server/app/memory/policy.py`
- Modified `server/tests/test_policy.py`
- Modified `server/tests/test_keys.py`
- Modified `DECISIONS.md`

### Sub-agent 4A (`6b5ffd7`)
- Created `server/app/memory/schemas.py`

### Sub-agent 4B (`9e72c5d`)
- Created `server/app/memory/pipeline.py`
- Created `server/app/memory/service.py`

### Sub-agent 4C (`c705a0d`)
- Created `server/tests/test_write_path.py`

### Step 4 Report & Logs (Step Commit)
- Updated `DECISIONS.md`
- Updated `BUILD_LOG.md`
- Created `reports/step-4.md`
- Created `reports/step-4-files.md`
- Created `reports/step-4.diff`

## 3. Libraries checked

- `sqlalchemy==2.1.9`: Checked `create_engine(..., hide_parameters=True)`, `pg_advisory_xact_lock(:lock_key)` bound parameters via `sa.text(...)`, and `Session` concurrency across threads.
- `pgvector==0.5.1`: Checked `pgvector.sqlalchemy.vector.VECTOR.Comparator.cosine_distance` (`<=>`) returning `Float` operator for candidate threshold and ordering.
- `pydantic==2.14.4`: Checked `@field_validator`, `Field(min_length=1)`, and `ConfigDict(from_attributes=True)`.
- `starlette==1.10.0` & `uvicorn==0.55.0`: Inspected `ServerErrorMiddleware.__call__` and `uvicorn.protocols.http.h11_impl.RequestResponseCycle.run_asgi` to confirm unhandled exceptions are re-raised to `uvicorn.error` (`logging.Filter` strips `exc_info`/`exc_text` and logs class name + request path only).
- `pytest==9.2.0`, `ruff==0.17.6`, `mypy==2.4.1`: Verified lint, formatting, strict typing across all 29 source files, and test execution.

## 4. Decisions

All recorded in `DECISIONS.md`:
- Pre-Step 4: Enabled `hide_parameters=True` on every `create_engine`; added catch-all `Exception` handler + `SanitizedUvicornErrorFilter` on `uvicorn.error`; expanded `normalize_policy_text` to strip leading non-alphanumerics/list numbering (`1.`, `2)`, `a)`) and collapse punctuation runs; set `disable_existing_loggers=False` in `migrations/env.py`.
- Step 4: Left `max_length=20_000` off `AddMemoryRequest.content` so >20,000-char payloads raise `TooLargeError` (413 `too_large`); committed `raw_inputs` before provider calls; dropped `> 300`-char facts individually (`counts.dropped`) and called `provider.embed` once per add; used deterministic SHA-256 `pg_advisory_xact_lock` per `(user_id, container_tag)` around S1–S3; used `cosine_distance <= 0.200001` for float32 `0.80` similarity threshold and superseded all lower/equal-trust contradicting candidates in one transaction while quarantining if any contradicting candidate has strictly higher effective trust.

## 5. Differences from the plan

- **Per-fact >300-char handling & `counts.dropped`**: Per user instruction for Step 4, facts over 300 characters are dropped individually and counted (`AddCounts.dropped`) rather than failing the whole `add_memory` call.
- **Multi-candidate contradiction**: When multiple active candidates contradict, if any candidate has strictly higher effective trust, the new fact is quarantined and no existing memory is modified; otherwise all contradicting candidates are superseded in one transaction.

## 6. Commands run and results

- `cd server && uv run ruff check .`: `All checks passed!` (exit `0`).
- `cd server && uv run ruff format --check .`: `29 files already formatted` (exit `0`).
- `cd server && uv run mypy app migrations tests scripts`: `Success: no issues found in 29 source files` (exit `0`).
- `cd server && uv run pytest -q`: `188 passed in 6.90s` (exit `0`; includes all 17 `test_write_path.py` tests against real `cairn_test` PostgreSQL + pgvector).

## 7. Rules covered

- **T1**: `test_add_source_capped_by_key_ceiling_t1`
- **T2 & T3**: `test_add_eligibility_medium_high_and_instruction_t2_t3` (plus Step 3 `test_policy.py` cases)
- **T5**: `test_quarantined_fact_skips_supersession_and_corroboration_t5`
- **T6 & S2**: `test_duplicate_corroborates_without_raising_trust_t6_s2`
- **T8, T11 & S5**: `test_forget_memory_ceiling_cross_user_and_events_preserved_t8_t11_s5`
- **T10**: `test_memory_events_never_contain_fact_text_t10`, `test_unexpected_exception_returns_fixed_500_and_sanitizes_uvicorn_logs_t10`
- **S1 & T11**: `test_supersession_similarity_threshold_top5_and_scoping_s1_t11`
- **S3**: `test_contradiction_supersedes_equal_or_higher_and_quarantines_lower_s3`, `test_multi_candidate_contradiction_s3`

## 8. Open questions

- None.

## 9. Next step

Step 5: Read path

Step 4 complete. Type continue to start Step 5.
