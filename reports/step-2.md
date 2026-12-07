# Step 2 Report: Providers

## 1. Summary

Completed the Pre-Step 2 safety/cleanliness fixes (`truncate_all_tables` database-name guard, hard-coded `Vector(768)` in `0001_initial_schema.py`, removed `assert idx >= 0`) and implemented the LLM provider layer: `LLMProvider` protocol, extraction/judgement Pydantic schemas, `LLMUnavailableError` / `ExtractionFailedError`, deterministic `FakeProvider` (MD5 word hashing + Part 6.4 instruction heuristic), `OllamaProvider` (sync `httpx`, `/api/embed` and `/api/chat` with structured output and one retry), `get_provider()` factory, and deterministic `respx`/unit tests.

## 2. Files

### Pre-Step 2 Fixes (`b7ec333`)
- Modified `server/tests/conftest.py`
- Modified `server/migrations/versions/0001_initial_schema.py`
- Modified `server/tests/test_schema.py`
- Modified `DECISIONS.md`

### Sub-agent 2A (`c59e8c5`)
- Created `server/app/providers/__init__.py`
- Created `server/app/providers/base.py`
- Created `server/app/providers/fake.py`

### Sub-agent 2B (`783d567`)
- Created `server/app/providers/ollama.py`
- Created `server/app/providers/factory.py`

### Sub-agent 2C (`1c3005a`)
- Created `server/tests/test_providers.py`

### Step 2 Report & Logs (Step Commit)
- Updated `DECISIONS.md`
- Updated `BUILD_LOG.md`
- Created `reports/step-2.md`
- Created `reports/step-2-files.md`
- Created `reports/step-2.diff`

## 3. Libraries checked

- `ollama` (system binary `0.40.18-1.1` via `ollama --version`, binary routes `/api/embed` and `/api/chat`, and Ollama API docs): Verified `POST /api/embed` (`{"model": ..., "input": [...]}` returning `{"embeddings": [[...]]}`) and `POST /api/chat` (`{"model": ..., "messages": [...], "stream": false, "format": <JSON Schema>, "options": {"temperature": 0}}` returning `{"message": {"role": "assistant", "content": "<json>"}}`).
- `httpx==0.29.0`: Verified `httpx.Client`, `Client.post`, `Client.close`, `httpx.TimeoutException`, `httpx.ConnectError`, `httpx.TransportError`, and `httpx.Response`.
- `pydantic==2.14.4`: Verified `BaseModel.model_json_schema`, `BaseModel.model_validate_json`, `Field(min_length=1)`, and `pydantic.ValidationError`.
- `respx==0.23.1`: Inspected `respx.mock`, `Route.mock(side_effect=[...])`, and `route.call_count` / `route.calls` under `mypy --strict`.
- `pytest==9.2.0`, `ruff==0.17.6`, `mypy==2.4.1`: Verified lint, format, strict type checking, and test execution.

## 4. Decisions

All recorded in `DECISIONS.md`:
- Pre-Step 2: `truncate_all_tables` raises `RuntimeError` unless `engine.url.database` ends with `"_test"` or `"_test_migration"`; `0001_initial_schema.py` uses `Vector(768)` directly without importing `app.config`; removed no-op `assert idx >= 0`.
- Step 2: Checked Ollama `0.40.18-1.1` `/api/embed` and `/api/chat` shapes (`temperature: 0` placed inside `options`).
- Placed `get_provider()` in `app/providers/factory.py` to preserve disjoint sub-agent file ownership.
- Mapped `httpx.TimeoutException`, `httpx.ConnectError`, `httpx.TransportError`, and HTTP `502`/`503`/`504` to `LLMUnavailableError` (`llm_unavailable`) immediately; invalid HTTP statuses or invalid JSON/schema payloads retry once on `/api/chat` before raising `ExtractionFailedError` (`extraction_failed`).
- Noted that `FakeProvider` defines the Part 6.4 instruction heuristic locally in Step 2 and will import the canonical heuristic from `app/memory/policy.py` once created in Step 3.
- `FakeProvider.embed` returns `[1.0, 0.0, ...]` for inputs with zero matched words so pgvector `<=>` never returns `NaN`.
- Neither provider logs input text, fact text, or model output (T10).

## 5. Differences from the plan

- **Ollama `temperature: 0` placement**: In Ollama's `/api/chat` API (`ollama 0.40.18`), `temperature` is passed inside `"options": {"temperature": 0}` rather than as a top-level request field.
- **Factory file (`app/providers/factory.py`)**: Created alongside `ollama.py` under 2B so 2A and 2B never edit the same file.

## 6. Commands run and results

- `cd server && uv run ruff check .`: `All checks passed!` (exit `0`).
- `cd server && uv run ruff format --check .`: `16 files already formatted` (exit `0`).
- `cd server && uv run mypy app migrations tests`: `Success: no issues found in 16 source files` (exit `0`).
- `cd server && uv run pytest -v`: `52 passed in 2.32s` (exit `0`; 46 new provider tests + 6 schema tests, zero live Ollama/network calls).

## 7. Rules covered

- **T10** (never log fact text / secrets): `test_providers_never_log_input_or_output_t10` verifies neither `FakeProvider` nor `OllamaProvider` (including error/retry paths) logs input text or model output at `DEBUG` level.
- **T3** (advisory Part 6.4 instruction-like heuristic in `FakeProvider.extract`): `test_fake_provider_extract_instruction_patterns` covers all 13 contains phrases, all 8 starts-with prefixes, and benign facts.

## 8. Open questions

- None.

## 9. Next step

Step 3: Policy and keys

Step 2 complete. Type continue to start Step 3.
