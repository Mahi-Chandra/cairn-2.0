# Step 3 Report: Policy and Keys

## 1. Summary

Completed the Pre-Step 3 provider hardening fixes (`from None` exception sanitization, HTTP 404 `"model not available, run ollama pull"` mapping, Unicode-aware `FakeProvider` tokenization, singleton provider lifecycle closed at app shutdown, and `scripts/ollama_smoke.py`) and implemented the trust policy engine (`app/memory/policy.py`, shared directly with `FakeProvider`), standard JSON error envelope and exception handlers (`app/errors.py`), API key generation/hashing/bearer authentication (`app/auth/keys.py`), FastAPI dependencies (`app/deps.py`), and comprehensive policy/key/error test suites.

## 2. Files

### Pre-Step 3 Fixes (`6314494`)
- Modified `server/app/providers/ollama.py`
- Modified `server/app/providers/fake.py`
- Modified `server/app/providers/factory.py`
- Modified `server/app/main.py`
- Created `server/scripts/ollama_smoke.py`
- Modified `server/tests/test_providers.py`
- Modified `DECISIONS.md`

### Sub-agent 3A (`48bf2a5`)
- Created `server/app/memory/__init__.py`
- Created `server/app/memory/policy.py`
- Modified `server/app/providers/fake.py`

### Sub-agent 3B (`5737605`)
- Created `server/app/errors.py`
- Created `server/app/auth/__init__.py`
- Created `server/app/auth/keys.py`
- Created `server/app/deps.py`
- Modified `server/app/main.py`

### Sub-agent 3C (`fe94db6`)
- Created `server/tests/test_policy.py`
- Created `server/tests/test_keys.py`

### Step 3 Report & Logs (Step Commit)
- Updated `DECISIONS.md`
- Updated `BUILD_LOG.md`
- Created `reports/step-3.md`
- Created `reports/step-3-files.md`
- Created `reports/step-3.diff`

## 3. Libraries checked

- `fastapi==0.165.0`: Checked `FastAPI.add_exception_handler`, `RequestValidationError` (`errors()`, `body`), `Header`, and `Depends`.
- `starlette==1.10.0`: Checked `starlette.exceptions.HTTPException` and `starlette.types.ExceptionHandler` contravariance under `mypy --strict`.
- `sqlalchemy==2.1.9`: Checked `update()`, `or_()`, and `CursorResult.rowcount` narrowing (`isinstance(result, CursorResult)`) for atomic `last_used_at` updates.
- `pydantic==2.14.4`: Checked `ValidationError` cause omission (`from None`) so `input_value` does not leak into tracebacks.
- `pytest==9.2.0`, `ruff==0.17.6`, `mypy==2.4.1`: Verified lint, formatting, strict typing across `app migrations tests scripts`, and test execution.

## 4. Decisions

All recorded in `DECISIONS.md`:
- Pre-Step 3: Sanitized `OllamaProvider` exceptions with `from None` (T10); mapped HTTP 404 from Ollama to `LLMUnavailableError` with `"model not available, run ollama pull"`; made `FakeProvider.embed` tokenization Unicode-aware (`[^\W_']+(?:'[^\W_']+)*`); cached singleton provider (`get_cached_provider`) closed on FastAPI shutdown (`close_cached_provider`); added `server/scripts/ollama_smoke.py` outside `tests/`.
- Step 3: Made `app/memory/policy.py` the single home of the instruction heuristic and imported it in `FakeProvider`; normalized policy text with NFKC, Unicode `Cf` zero-width stripping, whitespace collapsing, and leading bullet/quote stripping; enforced uniform 401 `{"error": {"code": "unauthorized", "message": "Unauthorized."}}` across all missing/malformed/unknown/revoked keys with 60s throttled `last_used_at` updates; converted FastAPI validation and domain/provider exceptions into the standard Part 7 JSON envelope without echoing raw input.

## 5. Differences from the plan

- None.

## 6. Commands run and results

- `cd server && uv run ruff check .`: `All checks passed!` (exit `0`).
- `cd server && uv run ruff format --check .`: `25 files already formatted` (exit `0`).
- `cd server && uv run mypy app migrations tests scripts`: `Success: no issues found in 25 source files` (exit `0`).
- `cd server && uv run pytest -q`: `160 passed in 3.90s` (exit `0`; `scripts/ollama_smoke.py` verified not collected by pytest).

## 7. Rules covered

- **T1** (effective trust = min(source trust, key ceiling)): `test_effective_trust_matrix_t1`
- **T2** (active vs quarantined eligibility): `test_initial_status_eligibility_t2`
- **T3** (instruction-like heuristic + normalization + single source agreement): `test_instruction_heuristic_phrase_catalog_counts_t3`, `test_instruction_heuristic_all_contains_phrases_t3`, `test_instruction_heuristic_all_starts_with_phrases_t3`, `test_instruction_heuristic_benign_facts_t3`, `test_instruction_heuristic_all_phrases_t3`, `test_instruction_heuristic_normalization_t3`, `test_fake_provider_agrees_with_policy_heuristic_t3`, `test_fake_provider_agrees_with_policy_heuristic_multiline_t3`
- **T8** (key forget ceiling check): `test_can_key_forget_matrix_t8`
- **T10** (never log or leak fact text, API keys, `key_hash`, or `Authorization` headers in logs or tracebacks): `test_providers_never_log_input_or_output_t10`, `test_key_auth_never_logs_secrets_or_authorization_header_t10`

## 8. Open questions

- `scripts/ollama_smoke.py` has not yet been run against a live Ollama instance with `nomic-embed-text` and `llama3.2` pulled; offline lint, strict mypy, and pytest exclusion are verified.

## 9. Next step

Step 4: Write path

Step 3 complete. Type continue to start Step 4.
