# Cairn Reform Audit Report

**Repository:** Local project in `/home/gurt1004/Downloads/cairn 2.0` (cloned from `Mahi-Chandra/cairn`, `origin` remote detached)
**Date:** `2026-11-29`

---

## 1. Verification Gates (Observed Runs)

| Check | Command (from `server/`) | Result |
|---|---|---|
| Lockfile consistency | `uv lock --check` | Passed (`68` packages resolved) |
| Lint | `uv run ruff check app migrations tests scripts ../eval ../scripts` | All checks passed |
| Formatting | `uv run ruff format --check app migrations tests scripts ../eval ../scripts` | Passed (`62` files already formatted) |
| Strict type check | `uv run mypy app migrations tests scripts ../eval` | Passed (`0` issues in `61` source files) |
| Full test suite | `uv run pytest -q` | **`260 passed`** in `35.45s` (`16` test modules) |
| Reform replay eval (`FakeProvider`) | `PYTHONPATH=. uv run python ../eval/run_reform_eval.py` | `30/30` recall, `0/15` injection activation at `0.60`/`0.70`/`0.80` (`reports/eval-reform.md`) |

---

## 2. Security & Hygiene Audit Checks

- **DOM / XSS safety (`server/app/`):** `rg -n "innerHTML|outerHTML|insertAdjacentHTML|eval\(|new Function|\|safe" server/app/` -> `0` matches.
- **SQL injection & non-deterministic `hash()` (`server/app/`):** `rg -n "\bhash\(|execute\(f\"|text\(f\"|execute\(f'|text\(f'" server/app/` -> `0` matches.
- **Secrets in git:** `git ls-files | rg "\.env($|\.)|\.pem$|\.key$|\.sqlite|\.db$|dump|secret"` -> `.env.example` only.
- **README em-dashes:** `rg -n "—" README.md` -> `0` matches.
- **Console media binary:** `server/app/console/static/console-bg.mp4` re-encoded from `~37 MB` to `5.7 MB` (`1280x720`, 30fps, CRF 25).
- **Rate limiting & session revocation:** `rate_limit_buckets` moved per-key rate limits into PostgreSQL (`app/auth/rate_limit.py`); `users.session_version` enables central revocation via `POST /sessions/revoke-all`.

---

## 3. Reform Coverage (`reform.md` Phases 0-5)

- **Phase 0 (Hosted Providers & 512-dim Migration):** `AnthropicProvider` (`app/providers/anthropic.py`), `VoyageEmbedder` (`app/providers/voyage.py`), `CompositeProvider` (`app/providers/factory.py`), `0002_reform_schema.py` (`vector(512)`), `verify_embedding_schema_dim` (`app/db.py`), and `/healthz` provider-name reporting (`app/main.py`). Tested offline via `respx` in `tests/test_extraction_parse.py`.
- **Phase 1 (Claude Desktop Config & Personal Preferences):** Documented in `README.md` with dedicated `claude-desktop-self` (`kind="self_chat"`) key flow.
- **Phase 2 (Extraction, Evidence, Async Queue, Self-Chat Trust, Attribute Supersession):** `parse_structured_extraction_json`, `has_grounded_evidence`, `decide_self_chat_initial_status`, `enqueue_ingest_job` (`POST /v1/ingest`, `GET /v1/ingest/{job_id}`, MCP `ingest`), `BackgroundIngestWorker` (`app/memory/worker.py`), and attribute-first `find_supersession_candidates` (`app/memory/pipeline.py`). Tested in `test_extraction_parse.py`, `test_evidence_check.py`, `test_self_chat_trust.py`, `test_supersession_attribute.py`, `test_idempotency.py`, and `test_mcp.py`.
- **Phase 3 (Export Importer):** `server/scripts/import_claude_export.py` & `scripts/import_claude_export.py`, tested in `test_export_importer.py` (`--dry-run`, >4000-char skip & count, human-only filter, `/v1/ingest/batch` batches of 20, idempotent `source_key`, quarantine by default).
- **Phase 4 (Console UX):** `/about` ("What Cairn Knows"), grouped `/review` batches + `/review/approve-batch`, `/memories` supersession history, inline edit (`POST /memories/{id}/edit`), and activity summary, tested in `test_console_reform.py`.

---

## 4. Remaining Manual Deployment / Live Verification Steps

1. **Rotate Render DB password** in your Render dashboard (since the prior DB URL was pasted in earlier setup).
2. **Set Render environment variables** (`LLM_PROVIDER=anthropic`, `ANTHROPIC_API_KEY`, `EXTRACTION_MODEL=claude-haiku-4-5`, `EMBEDDING_PROVIDER=voyage`, `VOYAGE_API_KEY`, `EMBEDDING_MODEL=voyage-3-lite`, `EMBEDDING_DIM=512`), deploy, and run `alembic upgrade head` (plus `uv run python -m scripts.reembed_memories` if existing 768-dim rows exist).
3. **Run live Anthropic + Voyage evaluation** (`PYTHONPATH=. uv run python ../eval/run_reform_eval.py --provider anthropic`) to measure real LLM recall, ephemeral leakage, and `0.60`/`0.70`/`0.80` supersession thresholds.
4. **Test live Claude Desktop** end-to-end with a new `claude-desktop-self` key (`kind="self_chat"`) and the Personal Preferences prompt from `README.md`.
