# Step 0 — Baseline, Repo Migration, & Hygiene

## 1. Summary

- Migrated the codebase cleanly via orphan transfer from hackathon repo `Mahi-Chandra/cairn` (`8d5af1f`) to personal repo `Mahi-Chandra/cairn-2.0`, updating `AGENTS.md` (Part 13 & Part 16) to use `app-build` merged `--no-ff` into `main` with `step-NN` tags.
- Removed `server/app/console/static/console-bg.mp4` (`5,963,867` bytes / `5.7 MiB`) and its `<video>` element in `base.html`, bringing the clean working tree to `6,440,014` bytes (`6.14 MiB`) across `142` tracked files, and added `.gitignore` rules for exports, archives, `.coverage`, and `pgdata/`.
- Added reproducible Postgres 16 + `pgvector` test and CI tooling (`docker-compose.test.yml`, `Makefile`, and `.github/workflows/ci.yml`).
- Verified `make db-down; time make check` exits `0` (`260 passed in 24.47s`, `uv lock --check`, `ruff`, `mypy`) and confirmed live Render health (`HTTP/2 200`, `dep-dc7b2a95efls73fqmmu0`, credentials rotated on `2026-12-01`).

## 2. Files changed

| Path | Status / Delta | Reason |
|---|---|---|
| `docker-compose.test.yml` | created (`19` lines) | Ephemeral `pgvector/pgvector:pg16` test DB (`cairn_test`) on `127.0.0.1:5432` with `tmpfs` and healthcheck. |
| `Makefile` | created (`26` lines) | Adds `db-up`, `db-down`, `test`, and `check` targets for repeatable local and CI runs. |
| `.github/workflows/ci.yml` | created (`48` lines) | Runs `make check` on `push`/`pull_request` to `main` and `app-build` against `pgvector/pgvector:pg16`. |
| `.gitignore` | modified (`+7/-1` lines) | Ignores `.coverage`, `*.zip`, `conversations.json`, `*export*.json`, `exports/`, and `pgdata/`. |
| `server/app/console/static/console-bg.mp4` | deleted (`5,963,867` bytes / `5.7 MiB`) | Drops binary video asset from initial repo to keep baseline lightweight until UI polish. |
| `server/app/console/templates/base.html` | modified (`+0/-3` lines) | Removes `<video>` element referencing deleted `console-bg.mp4` (to be re-added in UI polish). |
| `AGENTS.md` | modified (`+3/-2` lines) | Aligns Part 13 & Part 16 with `app-build` -> `--no-ff` merge to `main` and `step-NN` tags per `plan.md` §0.4. |
| `DECISIONS.md` | modified (`+5/-0` lines) | Logs Plan Step 0 migration, deferred video, test/CI harness, and credential rotation decisions. |
| `reports/steps/step-00-baseline.md` | created | Records Step 0 baseline report per `plan.md` Section 0.3. |
| `reports/steps/INDEX.md` | created | Initializes the Step Reports Index with the Step 0 baseline entry. |

## 3. Design decisions

- **Clean orphan transfer from `Mahi-Chandra/cairn` (`8d5af1f`) to `Mahi-Chandra/cairn-2.0` (`app-build` -> `main`)**:
  - *Trade-off*: Leaves legacy hackathon commit history (`in-pack: 620`, `size-pack: 40.05 MiB`, including a historical 37 MB video commit) in the archived hackathon repo rather than carrying it forward.
  - *Why chosen*: Starts `Mahi-Chandra/cairn-2.0` with a small pack and clean `--no-ff` `app-build` -> `main` merge history with `step-NN` tags; unreachable hackathon pack objects are pruned via `git gc --prune=now` on push.
- **Defer `console-bg.mp4` (`5,963,867` bytes / `5.7 MiB`) until UI polish**:
  - *Trade-off*: Console pages use the `.bg-scrim` CSS background without the ambient video until UI polish.
  - *Why chosen*: Keeps the baseline working tree at `6,440,014` bytes (`6.14 MiB`) across `142` tracked files while remaining straightforward to restore with a compressed asset later.
- **Ephemeral `tmpfs` test DB (`docker-compose.test.yml`) + socket-guarded `Makefile` (`db-up`/`test`/`check`)**:
  - *Trade-off*: Test data in `cairn_test` does not survive `make db-down`, so `make test` runs `alembic upgrade head` each time a fresh container starts.
  - *Why chosen*: Keeps test runs fast, isolated, and deterministic (`127.0.0.1:5432`, `cairn-test-db-1` healthy in `2.7s`), while reusing any already-listening Postgres service (such as GitHub Actions service containers) when port `5432` is reachable.
- **Single-source CI invocation (`make check` in `.github/workflows/ci.yml`)**:
  - *Trade-off*: Ties CI workflow execution to `make` and `server/uv.lock` on `ubuntu-latest`.
  - *Why chosen*: Ensures local `make check` and CI execute the exact same database migration, `pytest`, `uv lock --check`, `ruff`, and `mypy` gates.
- **Keep Render service `srv-dc5rs5l6e07s73bt60hg` pointed at `Mahi-Chandra/cairn-2.0`**:
  - *Trade-off*: Production runs on `cairn-2.0` (`app-build` auto-deploy) and any Render setting/deploy changes are gated by explicit user action.
  - *Why chosen*: Preserves explicit human control over production Render settings, environment variables, and manual deploys/migrations.

## 4. Verification evidence

- **Repository size & `.gitignore` checks**:
  - Hackathon repo before migration (`git count-objects -vH` on `Mahi-Chandra/cairn` @ `8d5af1f`): `in-pack: 620`, `size-pack: 40.05 MiB`.
  - Clean `cairn-2.0` working tree after removing `console-bg.mp4`: `6,440,014` bytes (`6.14 MiB`) across `142` tracked files; after pruning unreachable hackathon objects (`git gc --prune=now`), `git count-objects -vH` reports `in-pack: 172`, `size-pack: 3.11 MiB`.
  - `.gitignore` verified via `git check-ignore -v` for `.coverage`, `*.zip`, `conversations.json`, `*export*.json`, `exports/`, and `pgdata/`.
- **Clean-slate local test & quality suite (`make db-down; time make check`)**:
  - Exit status: `0` (`real 0m33.776s`).
  - `cairn-test-db-1`: healthy in `2.7s` (`pgvector/pgvector:pg16`, `cairn_test` on `127.0.0.1:5432`).
  - `alembic upgrade head`: succeeded (`0001`, `0002`).
  - `pytest -q`: `260 passed in 24.47s` (`0` failed, `0` errors).
  - `uv lock --check`: `Resolved 68 packages in 2ms`.
  - `ruff check`: `All checks passed!`
  - `ruff format --check`: `62 files already formatted`.
  - `mypy`: `Success: no issues found in 61 source files`.
- **Live Render deployment**:
  - `curl -i -sS https://cairn-814t.onrender.com/healthz` -> `HTTP/2 200`, `{"status":"ok","llm":"anthropic","embeddings":"voyage"}`.
  - Active deploy on `Mahi-Chandra/cairn-2.0`: `dep-dcb470l3rvls73ablfl0` (`fac494a7966a1860d33536999add157a1d15455a`, `Live`).
  - User confirmed Render DB password and `SESSION_SECRET` were rotated on `2026-12-01`.
- **GitHub Actions CI**:
  - `app-build` (`step-00` commit `fac494a`): **`completed / success`** — `https://github.com/Mahi-Chandra/cairn-2.0/actions/runs/47753330013`
  - `main` (`step-00` tag): **`completed / success`** — `https://github.com/Mahi-Chandra/cairn-2.0/actions/runs/47753537033`

## 5. Gate result

| Gate Item | Status |
|---|---|
| Clean orphan repo transfer to `Mahi-Chandra/cairn-2.0` (`app-build` -> `main`, `AGENTS.md` reconciled) | **PASS** |
| Binary bloat removed (`console-bg.mp4` deleted, `<video>` tag removed; `6.14 MiB` working tree, `size-pack: 3.11 MiB` vs `40.05 MiB`) | **PASS** |
| `.gitignore` covers `.coverage`, `*.zip`, `conversations.json`, `*export*.json`, `exports/`, `pgdata/` (`git check-ignore -v`) | **PASS** |
| Reproducible containerized test DB & `Makefile` (`make db-down; time make check` exit `0`, `260 passed in 24.47s`) | **PASS** |
| Lockfile, lint, format, and type-check gates (`uv lock --check`, `ruff check`, `ruff format --check`, `mypy`) | **PASS** |
| Live Render `/healthz` (`HTTP/2 200`, `dep-dcb470l3rvls73ablfl0` on `Mahi-Chandra/cairn-2.0`) and `2026-12-01` secret rotation confirmed | **PASS** |
| GitHub Actions CI run green on `Mahi-Chandra/cairn-2.0` (`app-build` & `main` runs both `success`) | **PASS** |

## 6. Open issues / follow-ups

- **Step 1**: Stale `processing` worker job recovery on crash / Render idle shutdown.
- **Step 2**: `HEAD /` returning `405`, Render `healthCheckPath: /healthz`, MCP OAuth discovery `404`s, and per-IP rate limiting.
- **Step 3**: Live Anthropic + Voyage replay eval, `S1_SIMILARITY_THRESHOLD` calibration, and `docs/ARCHITECTURE.md` rewrite.
- **Step 7 (or post-UI polish)**: Re-adding compressed background video during UI polish.

## 7. Next step readiness

- Ready to start **Step 1 — Ingest worker reliability** cleanly (Render is already deployed from `Mahi-Chandra/cairn-2.0`). Note that Step 1's live mid-flight redeploy check on Render will require user confirmation/action per the Render rule.
