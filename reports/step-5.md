# Step 5 Report: Read Path

## 1. Summary

Completed the Pre-Step 5 refinements (`forget_as_key` and `forget_as_console` without optional ceiling parameters, `AddMemoryResult.truncated`, short-circuit duplicate judging, `low_effective_trust` quarantine reason precedence, mid-judgement rollback test, and `0.80`/`0.79` similarity boundary test) and implemented the hybrid semantic + full-text read path (`app/memory/search.py`), search/profile schemas (`app/memory/schemas.py`), and `search_memories`/`get_profile` service entrypoints (`app/memory/service.py`) with `pgvector 0.8.7` `hnsw.iterative_scan = strict_order` and `nomic-embed-text` task prefixes.

## 2. Files

### Pre-Step 5 Fixes (`529cbca`)
- Modified `server/app/memory/schemas.py`
- Modified `server/app/memory/pipeline.py`
- Modified `server/app/memory/service.py`
- Modified `server/tests/test_write_path.py`
- Modified `DECISIONS.md`

### Sub-agent 5A (`e191cb6`)
- Created `server/app/memory/search.py`
- Modified `server/app/memory/schemas.py`
- Modified `server/app/memory/pipeline.py`

### Sub-agent 5B (`1f22374`)
- Modified `server/app/memory/service.py`

### Sub-agent 5C (`9ca954c`)
- Created `server/tests/test_search.py`

### Step 5 Report & Logs (Step Commit)
- Updated `DECISIONS.md`
- Updated `BUILD_LOG.md`
- Created `reports/step-5.md`
- Created `reports/step-5-files.md`
- Created `reports/step-5.diff`

## 3. Libraries checked

- `pgvector` PostgreSQL extension `0.8.7`: Ran multi-user `EXPLAIN` (`300` User B + `100` User A rows, `ANALYZE memories`, `enable_seqscan = off`); verified HNSW scan without `iterative_scan` returned `0` User A rows while `SET LOCAL hnsw.iterative_scan = strict_order` returned all `50` requested User A rows.
- `nomic-embed-text` (`nomic-ai/nomic-embed-text-v1.5` & Ollama model card): Verified asymmetric retrieval task prefixes `"search_document: "` (documents) and `"search_query: "` (queries).
- `sqlalchemy==2.1.9` & `pgvector==0.5.1`: Verified `func.websearch_to_tsquery("english", q)`, `Memory.tsv.op("@@")(tsq)`, `func.ts_rank_cd(Memory.tsv, tsq)`, and `Memory.embedding.cosine_distance(query_vec)` SQL compilation and execution against `cairn_test`.
- `pydantic==2.14.4`, `pytest==9.2.0`, `respx==0.23.1`, `ruff==0.17.6`, `mypy==2.4.1`: Verified schemas, mocked HTTP prefix tests, linting, formatting, and strict typing.

## 4. Decisions

All recorded in `DECISIONS.md`:
- Pre-Step 5: Split `forget_memory` into `forget_as_key` and `forget_as_console` sharing `_load_user_memory` and `_delete_memory_with_event`; added `AddMemoryResult.truncated`; broke on first `"duplicate"` in `resolve_and_store_active_fact`; prioritized `reason="low_effective_trust"` whenever `effective_trust == "low"`; added mid-judgement rollback and `0.80`/`0.79` boundary tests.
- Step 5: Enabled `SET LOCAL hnsw.iterative_scan = strict_order` in `search_memories` after verifying HNSW filtered-scan recall drop on `pgvector 0.8.7`; added `prepare_embed_texts` applying `"search_document: "` / `"search_query: "` only for `OllamaProvider` with `nomic-embed-text`; implemented deterministic RRF (`k = 60`) + trust weight + recency scoring; enforced `status == "active"`, `(user_id, container_tag)` scoping, limit 20, and 30-day window in `get_profile`.

## 5. Differences from the plan

- **HNSW `iterative_scan = strict_order`**: Added `SET LOCAL hnsw.iterative_scan = strict_order` before the filtered vector candidate query because `pgvector 0.8.7` HNSW with default `ef_search = 40` missed same-user rows in multi-user `EXPLAIN` testing.
- **`nomic-embed-text` Task Prefixes**: Applied `"search_document: "` (write) and `"search_query: "` (search) when `OllamaProvider` uses `nomic-embed-text`, keeping `FakeProvider` unprefixed.

## 6. Commands run and results

- Multi-user `EXPLAIN` benchmark on `cairn_test`: `hnsw_no_iterative` returned `0` rows; `hnsw_strict_order` returned `50` rows.
- `cd server && uv run ruff check .`: `All checks passed!` (exit `0`).
- `cd server && uv run ruff format --check .`: `31 files already formatted` (exit `0`).
- `cd server && uv run mypy app migrations tests scripts`: `Success: no issues found in 31 source files` (exit `0`).
- `cd server && uv run pytest -q`: `198 passed in 9.51s` (exit `0`).

## 7. Rules covered

- **T4 & T9** (quarantined exclusion by default, unverified labelling when included, profile exclusion): `test_search_excludes_quarantined_by_default_and_labels_unverified_t4_t9`, `test_profile_static_dynamic_limits_and_30_day_window_t4`
- **T11** (`user_id` and `container_tag` scoping in SQL): `test_search_and_profile_scoped_by_user_and_container_t11`, `test_search_multi_user_hnsw_iterative_scan_finds_all_user_matches`
- **T8 & S5** (split key/console forget): `test_forget_memory_ceiling_cross_user_and_events_preserved_t8_t11_s5`
- **S1** (boundary `0.80` vs `0.79` & duplicate short-circuit): `test_supersession_similarity_boundary_080_included_079_excluded_s1`, `test_resolve_stops_judging_at_first_duplicate_and_judges_all_otherwise_s1_s2`

## 8. Open questions

- None.

## 9. Next step

Step 6: MCP server

Step 5 complete. Type continue to start Step 6.
