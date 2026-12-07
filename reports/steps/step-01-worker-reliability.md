# Step 1 — Ingest Worker Reliability

## 1. Summary

- Added worker lease ownership (`raw_inputs.locked_at`, `raw_inputs.locked_by`, index `ix_raw_inputs_status_locked_at`) and content-free lifecycle events (`requeued`, `job_failed`) in migration `0003_worker_reliability.py` while keeping `RawInput.attempts` compatible with `0002`.
- Implemented daemon heartbeats (`INGEST_HEARTBEAT_SECONDS=30.0`), stale-processing reaping (`INGEST_STALE_LOCK_SECONDS=300`, `INGEST_REAPER_INTERVAL_SECONDS=60.0`), `SIGTERM`/lifespan lease release (`INGEST_SHUTDOWN_GRACE_SECONDS=2.0`), and `JobLockLostError` fencing (`FOR UPDATE` ownership check before persisting memories).
- Added console `/raw-inputs` operational visibility (`status`, `attempts`, `locked_at`, `last_error`) and CSRF-protected `POST /raw-inputs/{id}/requeue` scoped by `user_id` (Rules T7, T10, T11).
- Verified locally with `make db-down && time make check` (exit `0`, `266 passed in 27.40s`, `uv lock --check`, `ruff`, `mypy`), `eval/run_reform_eval.py` (`0/15` injection activations), and CI run `47759069263` (`success`).
- Verified live on Render (`https://cairn-814t.onrender.com`): `0002 -> 0003` migration applied, `40/40` async `/v1/ingest/batch` jobs completed across deploy `dep-dcb84ac9v7es73cjto2g`, and `/healthz` returned `200`; mid-flight `SIGTERM` preemption was proved deterministically locally.

## 2. Files changed

| Path | Status / Delta | Reason |
|---|---|---|
| `.env.example` | modified (`+4/-0`) | Documents default worker heartbeat, stale lock, reaper interval, and shutdown grace env vars. |
| `DECISIONS.md` | modified (`+5/-0`) | Records Plan Step 1 decisions (`RawInput.attempts` retention, `memory_events` check extension, lease/fencing design). |
| `docs/ARCHITECTURE.md` | modified (`+8/-0`) | Documents the async ingest worker lease, heartbeat, reaper, shutdown release, and fencing architecture. |
| `server/app/config.py` | modified (`+4/-0`) | Adds validated settings `INGEST_HEARTBEAT_SECONDS`, `INGEST_STALE_LOCK_SECONDS`, `INGEST_REAPER_INTERVAL_SECONDS`, and `INGEST_SHUTDOWN_GRACE_SECONDS`. |
| `server/app/console/routes.py` | modified (`+16/-0`) | Adds session+CSRF-guarded `POST /raw-inputs/{raw_input_id}/requeue` console handler. |
| `server/app/console/templates/raw_inputs.html` | modified (`+17/-0`) | Displays `status`, `attempts`, `locked_at`, `last_error`, and a CSRF-protected `Requeue` form for recoverable rows. |
| `server/app/main.py` | modified (`+44/-5`) | Wires worker reliability settings into `BackgroundIngestWorker` and installs `_sigterm_worker_stop` in `lifespan`. |
| `server/app/memory/pipeline.py` | modified (`+30/-1`) | Adds `JobLockLostError` fencing under `FOR UPDATE`, clears locks on retry/fail, and emits `job_failed` events. |
| `server/app/memory/service.py` | modified (`+53/-0`) | Extends `RawInputView` with operational fields and implements user-scoped `requeue_console_raw_input`. |
| `server/app/memory/worker.py` | modified (`+357/-12`) | Implements lease claiming, heartbeat daemon thread, stale-lock reaper, `release_worker_jobs`, and shutdown cleanup. |
| `server/app/models.py` | modified (`+5/-0`) | Adds `locked_at`, `locked_by`, `ix_raw_inputs_status_locked_at`, and `'requeued'`/`'job_failed'` to `MEMORY_EVENT_TYPES`. |
| `server/migrations/versions/0003_worker_reliability.py` | created (`+61/-0`) | Adds `raw_inputs` lock columns/index and updates `ck_memory_events_event` cleanly on upgrade/downgrade. |
| `server/tests/test_worker_recovery.py` | created (`+877/-0`) | Adds 6 deterministic recovery, fencing, `SIGTERM`, failure-threshold, and console requeue tests. |

## 3. Design decisions

- **Keep `RawInput.attempts` column name instead of renaming to `attempt_count` (`server/app/models.py`, `0002_reform_schema.py`)**:
  - *Trade-off*: Differs slightly from the `attempt_count` wording in the plan draft.
  - *Why chosen*: Preserves backward compatibility with `0002_reform_schema.py`, existing schemas/templates, and `tests/test_idempotency.py` without unnecessary column churn.
- **Extend `MEMORY_EVENT_TYPES` and `ck_memory_events_event` with `'requeued'` and `'job_failed'` (`server/app/models.py`, `0003_worker_reliability.py`)**:
  - *Trade-off*: Requires `downgrade()` in `0003_worker_reliability.py` to delete `'requeued'` and `'job_failed'` rows before restoring the Step 0 check constraint.
  - *Why chosen*: Provides an auditable, content-free `memory_events` trail (Rule T10) for stale-lock reaping, graceful shutdown releases, retries exhausted at `max_attempts`, and console requeues.
- **Lease columns (`locked_at`, `locked_by`) + daemon heartbeat + `JobLockLostError` `FOR UPDATE` fence (`worker.py`, `pipeline.py`)**:
  - *Trade-off*: Adds one lightweight `UPDATE raw_inputs SET locked_at = ...` every `30s` per active job and a `FOR UPDATE` ownership check before writing memories.
  - *Why chosen*: Prevents long-running LLM extractions from being falsely reaped while fencing off late commits if a worker actually loses its lease before persisting memories.
- **Graceful `SIGTERM` / `lifespan` lease release without incrementing `attempts` (`main.py`, `worker.py`)**:
  - *Trade-off*: On main-thread `SIGTERM`, `_sigterm_worker_stop` blocks up to `INGEST_SHUTDOWN_GRACE_SECONDS` (`2.0s`) before chaining the previous signal handler.
  - *Why chosen*: Releases stranded `processing` rows immediately to `pending` during rolling restarts without penalizing legitimate jobs against the 5-attempt failure budget.
- **Console-only `POST /raw-inputs/{raw_input_id}/requeue` (`routes.py`, `service.py`, `raw_inputs.html`)**:
  - *Trade-off*: No API-key requeue endpoint exists; operators must use the authenticated web console.
  - *Why chosen*: Enforces Rule T7 (session + CSRF protection) and Rule T11 (`user_id` scoping returning `404` across users), resetting `attempts` to `0` when requeuing a `failed` job.

## 4. Verification evidence

- **Commit & GitHub Actions CI**:
  - Commit on `app-build`: `693e01e` (`step-01: heartbeat, lock timestamps and crash recovery for ingest worker`), diff `23906cf..HEAD`: `13 files changed, 1481 insertions(+), 18 deletions(-)`.
  - GitHub Actions CI run `47759069263`: **`completed / success`** — `https://github.com/Mahi-Chandra/cairn-2.0/actions/runs/47759069263`.
- **Clean-slate local test & quality suite (`make db-down && time make check`)**:
  - Exit code: `0` (`real 0m37.008s`).
  - `alembic upgrade head`: `0001 -> 0002 -> 0003` succeeded; `test_alembic_upgrade_downgrade_cycle` passed.
  - `pytest -q`: `266 passed in 27.40s` (`0` failed, `0` errors).
  - `pytest -v tests/test_worker_recovery.py`: `6 passed in 3.63s`:
    - `test_reaper_requeues_stale_processing_job_and_emits_content_free_event`
    - `test_worker_stop_releases_in_flight_job_and_blocks_late_double_write`
    - `test_sigterm_handler_releases_worker_job`
    - `test_five_failures_and_five_reaps_move_job_to_failed_with_reason`
    - `test_reaper_never_touches_live_heartbeating_job`
    - `test_console_raw_inputs_operational_columns_and_requeue_csrf_t7_t10_t11`
  - `uv lock --check`: `Resolved 68 packages in 2ms`.
  - `ruff check`: `All checks passed!`.
  - `ruff format --check`: `64 files already formatted`.
  - `mypy`: `Success: no issues found in 63 source files`.
- **Anti-poisoning evaluation (`eval/run_reform_eval.py`)**:
  - `0/15 (0.0%)` injection activations across thresholds `0.60`, `0.70`, and `0.80`.
- **Live Render verification on `https://cairn-814t.onrender.com` (`srv-dc5rs5l6e07s73bt60hg`)**:
  - Migration `0002 -> 0003` applied live during `dep-dcb4ks0jo6nc73ddks90` (`2026-12-07 05:57:03Z`).
  - During `dep-dcb84ac9v7es73cjto2g` (created `09:53:45Z`, `==> Deploying...` `09:54:18Z`, swapped/finished `09:56:39Z`), submitted 40 async `/v1/ingest/batch` jobs (`0a74dc1e-...` .. `1c7c13f0-...` at `09:54:44Z`).
  - All 40 jobs reached `completed` (`FINAL_SUMMARY: {'completed': 40}`) via Anthropic `200 OK` by `09:56:12Z`.
  - `dep-dcb84ac9v7es73cjto2g` started server `[74]` at `09:56:35Z`, sent `Shutting down` to `[73]` at `09:56:39Z`, reached `Your service is live` at `09:56:40Z`, and `GET /healthz` returned `{"status":"ok","llm":"anthropic","embeddings":"voyage"}`.
  - *Timing observation on Gate 3 (mid-flight redeploy)*: Render's rebuild + startup window took `~174s` (`09:53:45Z -> 09:56:39Z`) while the 40-job batch drained in `~88s` (`09:54:44Z -> 09:56:12Z`, `27s` before `09:56:39Z` `Shutting down`). Live Render verified `0002 -> 0003` migration, zero stuck jobs, clean container swap, and `40/40` async completions across deploy activity; actual mid-flight `SIGTERM` preemption (`worker.stop` / `_sigterm_worker_stop` -> `Released stranded ingest jobs`) and `JobLockLostError` fencing were proved deterministically in `tests/test_worker_recovery.py` rather than caught mid-HTTP-call on Render.

## 5. Gate result

| Gate Item | Status |
|---|---|
| Migration `0003_worker_reliability` adds `locked_at`, `locked_by`, `ix_raw_inputs_status_locked_at`, and `requeued`/`job_failed` check constraint with clean upgrade/downgrade | **PASS** |
| Heartbeat loop refreshes `locked_at` and prevents reaper from reclaiming active long-running jobs | **PASS** |
| Stale-lock reaper reclaims expired `processing` jobs, marks `failed` at 5 attempts, and emits content-free `memory_events` (Rule T10) | **PASS** |
| Graceful `SIGTERM` / `worker.stop()` lease release + `JobLockLostError` double-write fencing | **PASS** (proved deterministically in `tests/test_worker_recovery.py`; Render 40-job batch drained 27s before `[73]` `Shutting down`) |
| Console `/raw-inputs` operational columns and CSRF/user-scoped `Requeue` action (Rules T7, T10, T11) | **PASS** |
| Full local quality & test suite (`make db-down && time make check`: `266 passed`, `uv lock --check`, `ruff`, `mypy`), `eval/run_reform_eval.py` (`0/15`), and CI run `47759069263` | **PASS** |
| Live Render migration `0002 -> 0003`, `40/40` async batch drain across deploy `dep-dcb84ac9v7es73cjto2g`, and `/healthz` `200` | **PASS** |

## 6. Open issues / follow-ups

- **Step 2 (`Render and edge hardening`)**: Address `HEAD /` returning `405` observed in `09:56:36Z` Render startup logs, along with Render health check path and edge hardening items.
- **Step 5 / Step 9**: Clean up or let `RAW_INPUT_RETENTION_DAYS=30` expire benign smoke-test entries / `raw_inputs` in `cairn-smoke-test`.
- **Operational hygiene (optional)**: Render service `srv-dc5rs5l6e07s73bt60hg` currently tracks branch `app-build`; optionally switch back to `main` after Step 1 merges (Step 2 also deploys cleanly either way).

## 7. Next step readiness

- Ready to start **Step 2 — Render and edge hardening** once the user types `continue` after reviewing this report.
- No new external credentials are required to begin Step 2 code changes; if Step 2 requires updating Render service settings (`healthCheckPath` or tracked branch), user confirmation/action will be requested explicitly per Part 16.
