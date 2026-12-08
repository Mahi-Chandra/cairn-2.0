# Step 2 — Render & Edge Hardening

## 1. Summary

- Extended `GET /healthz` (`_query_health_db`, `worker.last_heartbeat_age_seconds`) to report DB reachability, `pgvector_version`, active `llm`/`embeddings` providers, worker heartbeat age, and `pending_jobs` (HTTP `503` when DB is unreachable), and added `HEAD /` returning `200 OK` with empty body and strict security headers.
- Added deliberate `404` (`oauth_not_supported`) handlers for `GET /.well-known/oauth-protected-resource` and `/.well-known/oauth-protected-resource/mcp` (suppressing probe `404` logs to `DEBUG` in `RequestLoggingMiddleware`) so static-Bearer MCP clients fall back cleanly without log noise.
- Added `IPRateLimitMiddleware` (`IP_RATE_LIMIT_PER_MIN=30`, `TRUSTED_PROXY_CIDRS`, right-to-left `X-Forwarded-For` resolution) on `/healthz`, `/login`, `/auth/google/*`, `/.well-known/*`, and pre-DB/unauthorized `/mcp` requests, while keeping the 60/min DB-backed per-key bucket for authenticated `/mcp` and `/v1/*` traffic.
- Documented Render settings (`healthCheckPath: /healthz`), free-tier cold-start trade-offs, and a disabled-by-default keep-warm workflow template in `docs/DEPLOY.md`, and added 6 edge-hardening tests in `server/tests/test_edge_hardening.py` plus a UTC minute-boundary stabilization fix in `server/tests/test_api.py`.
- Verified locally (`272 passed in 25.74s`, `0/15` injection activations), on GitHub Actions CI (run `48037084870`), and live on Render (`dep-dcbti3mq1p3s73br2ivg` Live, `0` `405`s, live `30` -> `31st=429` burst test), completing **Milestone M1 — Reliable base** (`plan.md` §2.3).

## 2. Files changed

Diff `a9541d9..ce96258` (`12 files changed, 929 insertions(+), 50 deletions(-)`):

| Path | Status / Delta (`a9541d9..ce96258`) | Reason |
|---|---|---|
| `.env.example` | modified (`+1/-0`) | Documents default `IP_RATE_LIMIT_PER_MIN=30` edge rate-limit setting. |
| `DECISIONS.md` | modified (`+5/-0`) | Records Plan Step 2 decisions for MCP OAuth discovery `404`, per-IP limiting, and extended `/healthz` / `HEAD /`. |
| `docs/ARCHITECTURE.md` | modified (`+10/-1`, 11 lines changed) | Updates middleware stack diagram and edge/health probe documentation. |
| `docs/DEPLOY.md` | created (`+113/-0`) | Documents Render service settings, `healthCheckPath: /healthz`, env vars, cold-start trade-offs, and disabled-by-default keep-warm workflow. |
| `server/app/auth/rate_limit.py` | modified (`+189/-7`, 196 lines changed) | Adds `IPRateLimitMiddleware`, `check_ip_rate_limit`, and `TRUSTED_PROXY_CIDRS`-verified `resolve_client_ip` (`X-Forwarded-For` right-to-left walk). |
| `server/app/config.py` | modified (`+11/-0`) | Adds `IP_RATE_LIMIT_PER_MIN` (`30`) and `TRUSTED_PROXY_CIDRS` (`127.0.0.1/32`, `::1/128`, RFC1918/CGNAT) settings. |
| `server/app/console/routes.py` | modified (`+6/-0`) | Adds `@router.head("/")` returning `200 OK` with `_LANDING_SECURITY_HEADERS` and empty body. |
| `server/app/main.py` | modified (`+108/-11`, 119 lines changed) | Wires `IPRateLimitMiddleware`, extends `/healthz` with DB/`pgvector`/worker/queue checks, adds `/.well-known/oauth-protected-resource*` `404` handlers, and downgrades probe `404` logs to `DEBUG`. |
| `server/app/mcp_server/auth.py` | modified (`+28/-28`, 56 lines changed) | Rejects malformed/missing `Bearer` headers before DB lookup and applies `check_ip_rate_limit` on `/mcp` auth failures via shared `error_response`. |
| `server/app/memory/worker.py` | modified (`+17/-0`) | Tracks `_last_heartbeat_at` in `BackgroundIngestWorker` and exposes `last_heartbeat_age_seconds()` for `/healthz`. |
| `server/tests/test_api.py` | modified (`+18/-3`, 21 lines changed) | Updates `/healthz` payload assertions and pins `app.auth.rate_limit.datetime.now` in `test_per_key_rate_limiting_across_rest_and_mcp` to prevent UTC minute-boundary flakes. |
| `server/tests/test_edge_hardening.py` | created (`+423/-0`) | Adds 6 tests covering `HEAD /`, extended `/healthz` (`200`/`503`), OAuth discovery `404` + `DEBUG` logging, per-IP `30/min` limits, `X-Forwarded-For` proxy trust, and `256 KB` `413` caps. |

## 3. Design decisions

- **Deliberate `404` (`oauth_not_supported`) for `/.well-known/oauth-protected-resource*` (`server/app/main.py`)**:
  - *Trade-off*: External MCP clients probing OAuth protected-resource metadata receive a typed JSON `404` rather than OAuth discovery JSON.
  - *Why chosen*: Verified against installed `mcp==2.3.0` (`mcp/shared/auth.py::ProtectedResourceMetadata` requires `authorization_servers: list[AnyHttpUrl]` with `min_length=1`, while `mcp/client/auth/utils.py::handle_protected_resource_response` falls back cleanly on `404`). Because `/mcp` uses static console-minted Bearer keys with no OAuth 2.0 Authorization Server, `404` is RFC-accurate and `RequestLoggingMiddleware` suppresses those probe `404`s to `DEBUG`.
- **In-memory sliding-window per-IP limiter (`IPRateLimitMiddleware`, `IP_RATE_LIMIT_PER_MIN=30`) instead of DB writes (`server/app/auth/rate_limit.py`, `server/app/mcp_server/auth.py`)**:
  - *Trade-off*: Per-IP buckets are process-local in memory (reset on restart and not shared across multiple web workers), unlike the DB-backed per-key bucket (`RATE_LIMIT_REQUESTS_PER_MINUTE=60`).
  - *Why chosen*: Public probes and unauthenticated/malformed `/mcp` flood traffic must be shed with `429` + `Retry-After: 60` before opening Postgres transactions or exhausting the DB pool.
- **Right-to-left `X-Forwarded-For` resolution gated by `TRUSTED_PROXY_CIDRS` (`server/app/auth/rate_limit.py`, `server/app/config.py`)**:
  - *Trade-off*: Direct peers outside `TRUSTED_PROXY_CIDRS` cannot override their IP via `X-Forwarded-For`, and non-standard proxy CIDRs must be configured explicitly if not in loopback/RFC1918/CGNAT ranges.
  - *Why chosen*: Prevents clients from bypassing the 30/min per-IP limiter by forging `X-Forwarded-For`, while accurately extracting the client IP behind Render's TLS edge proxy (`--proxy-headers`).
- **Landing `HEAD /` `200 OK` plus `healthCheckPath: /healthz` (`server/app/console/routes.py`, `server/app/main.py`, `docs/DEPLOY.md`)**:
  - *Trade-off*: Keeps `HEAD /` lightweight without running DB queries while `/healthz` performs a fast `pg_extension` + `raw_inputs` count check.
  - *Why chosen*: Eliminates `405 Method Not Allowed` log entries from default `HEAD /` probes while giving Render's `/healthz` probe real DB, `pgvector`, worker heartbeat, and queue depth visibility.
- **Keep-warm GitHub Actions workflow documented as disabled-by-default in `docs/DEPLOY.md` (`docs/DEPLOY.md`)**:
  - *Trade-off*: Render's free tier continues to spin down after ~15 minutes of inactivity (~12–25s cold start on wake).
  - *Why chosen*: Avoids silently burning Render monthly free instance-hours via an active cron workflow; operators opt in explicitly or upgrade to a paid always-on instance.
- **Pin UTC `datetime.now` in `test_per_key_rate_limiting_across_rest_and_mcp` (`server/tests/test_api.py`)**:
  - *Trade-off*: Fixes the test clock inside one rate-limit test via `monkeypatch`.
  - *Why chosen*: Eliminates non-deterministic failures when the test crosses a UTC minute boundary between requests in the DB-backed `rate_limit_buckets` window.

## 4. Verification evidence

- **Code commit & GitHub Actions CI**:
  - Commit on `app-build`: `ce96258` (`step-02: health checks, HEAD probe, OAuth discovery, per-IP rate limiting`), diff `a9541d9..ce96258`: `12 files changed, 929 insertions(+), 50 deletions(-)`.
  - GitHub Actions CI (`app-build` `ce96258`): run `48037084870` — **`completed / success`** (`https://github.com/Mahi-Chandra/cairn-2.0/actions/runs/48037084870`).
- **Clean-slate local quality & test suite (`make db-down && time make check`)**:
  - Exit status: `0` (`real 0m36.023s`).
  - `pytest -q`: **`272 passed in 25.74s`** (`0` failed, `0` errors).
  - `pytest -v tests/test_edge_hardening.py`: **`6 passed in 4.28s`**:
    - `test_head_root_returns_200_empty_body`
    - `test_healthz_reports_db_pgvector_worker_heartbeat_and_pending_jobs`
    - `test_oauth_protected_resource_probes_return_deliberate_404_at_debug_level`
    - `test_ip_rate_limit_30_per_min_on_unauthenticated_routes_and_mcp_preflight`
    - `test_ip_rate_limiter_honors_xff_only_from_trusted_proxy`
    - `test_body_size_cap_256kb_returns_typed_413`
  - `uv lock --check`: `Resolved 68 packages in 2ms`.
  - `ruff check`: `All checks passed!`.
  - `ruff format --check`: `65 files already formatted`.
  - `mypy`: `Success: no issues found in 64 source files`.
- **Anti-poisoning evaluation (`eval/run_reform_eval.py`)**:
  - `0/15 (0.0%)` injection activations across thresholds `0.60`, `0.70`, and `0.80`.
- **Live Render verification (`https://cairn-814t.onrender.com`, service `srv-dc5rs5l6e07s73bt60hg`)**:
  - Deploy `dep-dcbti3mq1p3s73br2ivg` (`ce96258`): **`Live`** (`finished 2026-12-08T10:18:03Z`), `healthCheckPath: /healthz`.
  - `GET /healthz` -> **`200`**:
    ```json
    {"status":"ok","db":"ok","db_reachable":true,"pgvector_version":"0.8.7","llm":"anthropic","embeddings":"voyage","worker_last_heartbeat_age_seconds":0.029,"pending_jobs":0}
    ```
  - `HEAD /` -> **`HTTP/2 200`**, `content-length: 0`, strict CSP headers present.
  - `GET /.well-known/oauth-protected-resource` & `GET /.well-known/oauth-protected-resource/mcp` -> **`404`**:
    ```json
    {"error":{"code":"oauth_not_supported","message":"Static Bearer API key required; OAuth discovery is not enabled."}}
    ```
    (`DEBUG` log suppression in `app.request`).
  - Render logs audit (`10:18:00`–`10:21:05Z` post-startup): `0` `405` entries (`HEAD /` at `10:18:02` and `10:20:53` both returned `200 OK`), `0` unexpected `404` entries (`10.237.27.80` Render `/healthz` checks all `200 OK`).
  - Live per-IP limiter check (`IP_RATE_LIMIT_PER_MIN=30`): `3` earlier probes (`GET /healthz`, `GET /.well-known/oauth-protected-resource`, `GET /.well-known/oauth-protected-resource/mcp`) + `27` `/healthz` burst requests = `30` succeeded, and the `31st` unauthenticated request (`#28` in burst) returned **`429`** with `Retry-After: 60` and `{"error":{"code":"rate_limited","message":"Rate limit exceeded."}}`.

## 5. Gate result

| Gate Item | Status |
|---|---|
| `GET /healthz` checks DB reachability, `pgvector` version, provider names, `worker_last_heartbeat_age_seconds`, and `pending_jobs` (`200` healthy / `503` DB unreachable) | **PASS** |
| `HEAD /` returns `200 OK` with empty body and strict security headers (`0` `405` entries in live Render logs) | **PASS** |
| `/.well-known/oauth-protected-resource*` returns deliberate `404` (`oauth_not_supported`) with probe `404` logs suppressed to `DEBUG` | **PASS** |
| Per-IP unauthenticated rate limit (`IP_RATE_LIMIT_PER_MIN=30`) on public/unauth routes and pre-DB `/mcp` auth failures with `TRUSTED_PROXY_CIDRS`-gated `X-Forwarded-For` (`30` ok, `31st` -> `429` + `Retry-After: 60` live) | **PASS** |
| Shared `256 KB` body limit (`413 too_large`) and `docs/DEPLOY.md` documenting Render settings, cold-start trade-offs, and disabled-by-default keep-warm workflow | **PASS** |
| Local verification (`make db-down && time make check`: `272 passed in 25.74s`, `uv lock --check`, `ruff`, `mypy`, `eval/run_reform_eval.py` `0/15`), CI run `48037084870`, and live Render `dep-dcbti3mq1p3s73br2ivg` | **PASS** |
| **Milestone M1 — Reliable base (`plan.md` §2.3)** | **PASS (Complete)** |

## 6. Open issues / follow-ups

- **Step 3 (`Eval calibration & architecture docs`)**: Run live Anthropic + Voyage replay evaluation (`eval/run_reform_eval.py --provider anthropic`), calibrate `S1_SIMILARITY_THRESHOLD`, and perform the full rewrite of `docs/ARCHITECTURE.md`.
- **Step 5 / Step 9**: Clean up or let `RAW_INPUT_RETENTION_DAYS=30` expire benign smoke-test entries / `raw_inputs` in `cairn-smoke-test`.
- **UI polish (deferred from Step 0)**: Re-add compressed `console-bg.mp4` when UI polish runs.

## 7. Next step readiness

- Ready to proceed to **Step 3** after merging `app-build` -> `main` with tag `step-02` and user confirmation (`continue`).
- **Required before Step 3 starts**: Step 3 (`plan.md` §5 & §3 Step 3) runs `eval/run_reform_eval.py --provider anthropic` against live Anthropic and Voyage APIs locally (with a spend cap). Ensure local `.env` or runtime shell provides `ANTHROPIC_API_KEY` and `VOYAGE_API_KEY` before executing Step 3 evaluation sweeps.
