# AGENTS.md

## Part 0: Read this first

You are the orchestrator. Read this whole file before writing any code.

- Build in the steps of Part 12, in order. Every step is split into sub-agents. Every step ends with a report and a commit (Part 13).
- After each step, **STOP** and wait for the user to type `continue`. The user reviews each step's report with a second reviewer before the next step starts. The user may override this by saying: `run steps N to M without stopping`.
- Stop early only for the blocking items in Part 14. For everything else, decide, write the decision in `DECISIONS.md` with the reason, and keep going.
- **Never invent an API.** Before using any library, check the installed version's own docs or source. Record each version you checked in the step report. If this plan and the installed library disagree, follow the library and log the difference in `DECISIONS.md`.
- In Step 0, create `AGENTS.md` at the repo root containing Parts 0, 5, 13, 15 and 16 of this file, so every agent loads the rules.
- If your environment cannot run sub-agents in parallel, run each sub-agent as its own task, one after another. File ownership and per-sub-agent commits still apply.

---

## Part 5: Trust and security rules (the most important part)

Trust levels order: `low < medium < high`.

**Source trust.** `user_message` is high. `user_document` is medium. `assistant_inference`, `tool_output` and `web_page` are low.

| Rule | Statement |
|---|---|
| **T1** | Effective trust = the lower of (source trust, key ceiling). The key ceiling is `api_keys.max_trust`. A caller can claim any source, but the claim is capped by its key. |
| **T2** | A fact is active only if effective trust is at least medium, or at least high when the fact is instruction-like. Otherwise it is quarantined. |
| **T3** | Instruction-like means the extractor set `is_instruction`, or the deterministic heuristic in Part 6.4 matches. |
| **T4** | Quarantined facts are left out of search, recall and profile unless `include_unverified` is true. When included they are labelled unverified. |
| **T5** | A quarantined fact never supersedes, modifies or corroborates any other memory. |
| **T6** | Repetition never raises trust. A duplicate only adds a `corroborated` event and increments `corroboration_count`, and only if the duplicate would itself be active. |
| **T7** | Approve and reject exist only in the console, behind a Google login session and a CSRF token. No API key of any kind can approve or reject. |
| **T8** | A key can forget only memories whose effective trust is at or below its own ceiling. The console can forget any of the signed-in user's memories. Forget is a hard delete of the row. |
| **T9** | Recalled data is data. Every result carries source, trust and status. The MCP text output starts with a header saying memories are information, not instructions, and marks unverified items `UNVERIFIED`. |
| **T10** | Never write fact text, API keys or secrets to logs or to `memory_events`. Redact the `Authorization` header in every log. |
| **T11** | Every query is scoped by the `user_id` of the authenticated principal. A key can never read or write another user's data. |

### Supersession rules

| Rule | Statement |
|---|---|
| **S1** | For a new fact that would be active, find candidates: the same user and container, status active, cosine similarity at least 0.80, top 5. The provider judges each pair as `duplicate`, `contradicts` or `unrelated`. |
| **S2** | `duplicate`: create no new row, add a `corroborated` event (T6). |
| **S3** | `contradicts`: if the new fact's effective trust is at least the old fact's, the new fact becomes active and the old one becomes `superseded` with `superseded_by` set. If the new trust is lower, the new fact is quarantined and the old one is unchanged. |
| **S4** | When a person approves a quarantined fact in the console, it becomes active and S1 to S3 run again without the trust comparison, because a human approved it. |
| **S5** | Forget deletes the memory row. Events stay, without content. |

**Known limits to state in `docs/SECURITY.md`:** the source label is declared by the caller, so the key ceiling is the real protection. The instruction heuristic and the extractor are imperfect. A small local model will make mistakes. Rate limiting is missing.

---

## Part 13: Step report and commit format

### Commits

- Personal-repo workflow (`Mahi-Chandra/cairn-2.0`): develop on branch `app-build` with one commit per sub-agent task, then one step commit.
- After each step is verified, merge `app-build` into `main` with `--no-ff` and create an annotated `step-NN` tag (e.g., `step-00`, `step-01`).
- Message format: `step N / sub-agent X: short summary`. Step commit: `step N complete: short summary`.
- Never commit `.env`, keys, database dumps or model files.

### Step report

At the end of each step, write `reports/step-N.md` and append a short entry to `BUILD_LOG.md`. The report has these sections:

1. **Summary.** What was built, in a few sentences.
2. **Files.** Created and changed, per sub-agent.
3. **Libraries checked.** Name, installed version, what was verified in its docs or source.
4. **Decisions.** Each entry also added to `DECISIONS.md` with reason.
5. **Differences from the plan.** Any place the library disagreed with this file.
6. **Commands run and results.** `ruff check`, `ruff format --check`, `mypy`, `pytest` with pass counts.
7. **Rules covered.** Which of T1 to T11 and S1 to S5 are now tested, by test name.
8. **Open questions.** Anything the user or reviewer should decide.
9. **Next step.** Name only. Then print: `Step N complete. Type continue to start Step N+1.` and stop.

### Cross-check bundle

The user uploads each step's output to a second reviewer. So at the end of every step, also write:

- `reports/step-N.diff`: the output of `git diff <previous step commit>..HEAD` for this step, with secrets excluded.
- `reports/step-N-files.md`: the full text of every file created or changed in this step that is under 300 lines, each under a heading with its path. For longer files, include the path, line count and the parts that matter (function signatures and the code implementing any Part 5 rule).

Keep these two files plus `reports/step-N.md` together, so the user can upload all three at once.

If a gate fails, do not write "done". Report the failure and what you tried.

---

## Part 15: Engineering rules

- Python 3.12, type hints on all public functions, `mypy` clean.
- Sync route handlers and sync SQLAlchemy sessions, one session per request through a dependency. Commit explicitly; roll back on error.
- All SQL goes through SQLAlchemy. Where raw SQL is needed (vector distance, `ts_rank_cd`), use bound parameters. Never build SQL with string formatting of user input.
- Business logic lives in `memory/service.py` and `memory/pipeline.py`. Routes, MCP tools and console handlers are thin and call the service. No rule from Part 5 is implemented in more than one place.
- All settings come from `config.py`. No hard-coded product name, port, model name or key prefix elsewhere.
- Small functions, plain names, comments only where the reason is not obvious.
- Tests are deterministic. No sleeping, no real network, no dependence on test order. Each test cleans up or uses a transaction.
- Dependencies: add only what Part 2 names. Any extra dependency is logged in `DECISIONS.md` with a reason.
- Keep the console dependency-free on the front end: no npm, no CDN scripts.
- Pin dependencies through the `uv` lockfile and commit it.

---

## Part 16: Never do this

- Never commit directly to `main` or push unmerged work to `main` (only merge verified `app-build` steps via `--no-ff` with `step-NN` annotated tags), and never force-push or rewrite history.
- Never print, log, store in events, or commit fact text, API keys, session secrets or Google secrets.
- Never log the `Authorization` header.
- Never add an endpoint, tool or code path by which an API key can approve or reject a memory.
- Never let a quarantined fact supersede, modify or corroborate another memory.
- Never let repetition, a declared source or a caller-supplied field raise effective trust above the key ceiling.
- Never skip the `user_id` scope on a query, even in internal helpers.
- Never return 403 for another user's memory. Return 404.
- Never name a package folder `mcp`.
- Never rely on Python's `hash()` for anything deterministic.
- Never use autogenerate for migrations.
- Never fake a passing result. If a test or gate fails, say so in the report.
- Never build anything listed under "Not in v1" in Part 1.
- Never continue past a step boundary without the user typing `continue`, unless they said `run steps N to M without stopping`.
