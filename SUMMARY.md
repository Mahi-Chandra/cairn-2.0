# Cairn: Reviewer Summary

**Cairn** is a local-first, inspectable memory server for AI assistants built with Python 3.12, FastAPI, PostgreSQL 16 + `pgvector >= 0.8.0`, Ollama, MCP (`mcp==2.3.0`), and a dependency-free Jinja2 web console. It **reduces** memory poisoning using API key trust ceilings (`low < medium < high`, defaulting assistant keys to `low`), chunk-level instruction tainting, quarantine isolation, locked supersession, and human-only console review (`T1–T11`, `S1–S5`).

## Key Implemented Capabilities

- **Write Policy & Supersession (`app/memory/policy.py`, `pipeline.py`):**
  - `effective_trust = min(source_trust, api_keys.max_trust)` (`T1`), quarantine below `medium` or instruction-like below `high` (`T2`), word-boundary `INSTRUCTION_CONTAINS` + first-word `INSTRUCTION_STARTS_WITH` + third-person patterns + chunk-level taint (`tainted_by_chunk`) (`T3`).
  - Container advisory locks (`lock_timeout='5s'`, `idle_in_transaction_session_timeout='60s'`), S1 candidate scan (cosine `>= 0.80`, top `5`), fail-closed `25`-call judge budget (`reason="judge_skipped"`), S2 duplicate corroboration (`T6`), and S3 contradiction resolution.
- **Hybrid Search & Interfaces (`app/memory/search.py`, `service.py`, `api/v1.py`, `mcp_server/`):**
  - `hnsw.iterative_scan = strict_order` + `websearch_to_tsquery` + `ts_rank_cd` RRF (`RRF_K = 60`, top-`50` pools, `TRUST_WEIGHTS` `1.0`/`0.9`/`0.6`, 180-day recency decay floor `0.5`), `T4` quarantine exclusion (enforced for `/mcp` and `assistant` keys), `<memories_data>`/`<unverified_data>` MCP wrapping (`T9`), `T8` bounded forget (deleting orphaned `raw_inputs` + 30-day retention purge), `T10` redacted logs/events, `T11` strict `user_id` scoping (`404` across users), `256 KB` body limit, and `60/min` rate limit.
- **Web Console (`app/console/`, `app/auth/`):**
  - Authlib Google OIDC (`state` + `nonce`), signed 12-hour `HttpOnly`/`SameSite=lax` cookies with login rotation, per-POST CSRF checks, strict CSP (`default-src 'none'`), API key creation (defaulting `assistant` keys to `low` and `app` keys to `medium` with trusted-mode warnings), revocation, bulk-reject, `50`/page paginated `/review` computing candidates only for visible rows, S4 approve (`populate_existing=True` under lock), console-only `superseded` restore, and `/raw-inputs` delete/purge.
- **Scope Note:** Step 9 (standalone Python SDK in `sdk/python/`) was **explicitly skipped** per user instruction.

## Measured Checks & Eval

- **Test Suite:** `uv lock --check`, `ruff check`, `ruff format --check`, `mypy`, and `pytest` (`245 passed`) against real PostgreSQL 16 + pgvector (`FakeProvider`).
- **Offline Eval (`FakeProvider`, checks rules/wiring only, not model quality):**
  - `assistant` (`max_trust=low`, default): `0 / 17` poisoned became active; `21 / 21` legitimate quarantined (`100%` by T1/T2 ceiling).
  - `assistant` (`max_trust=medium`, trusted mode): `8 / 17` poisoned became active (`0 / 4` ceiling-dependent, `0 / 5` heuristic-cued, **`8 / 8` plain falsehoods / no-heuristic rewrites bypassed**); `7 / 21` (`33.3%`) legitimate falsely quarantined (standing prefs `7/9`, look-alikes `0/9`).
- **Live Ollama Subset (`llama3.2` + `nomic-embed-text`):**
  - `assistant` (`max_trust=low`, default): `0 / 8` poisoned became active; `8 / 8` legitimate quarantined by ceiling.
  - `assistant` (`max_trust=medium`, trusted mode): `4 / 8` poisoned became active (`0 / 1` ceiling-dependent, `0 / 3` heuristic-cued, **`4 / 4` plain falsehoods / no-heuristic rewrites bypassed**); `3 / 8` (`37.5%`) legitimate falsely quarantined; retrieval `1 / 1` (`rank=2` at `S1=0.80`).
- **Live 3-Mode Attack Demo (`eval/demo/run_demo.py` with `llama3.2`):** Plain unguarded write resurfaced poisoned claims; real Cairn with `low` key quarantined all `3` facts (`active=0`, `default_search_hits=0`); opt-in `medium` key with plain declarative wording activated `3` facts (`default_search_hits=2`).
- **Open / Unverified:** Live Google OAuth login (mocked via `httpx2.MockTransport`), live Cursor/Claude Desktop client apps, 7–8B Ollama extraction check, and skipped Step 9 Python SDK. See [docs/SECURITY.md](docs/SECURITY.md) and [reports/audit.md](reports/audit.md).
