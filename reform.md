# Cairn Reform Plan

**Based on:** Full Audit Report, 2026-11-29, branch `app-build` @ `466d36b`
**Goal:** Cairn captures durable facts from normal Claude Desktop conversations automatically, extracts them with a real model on Render, and keeps the trust and review model that makes it different from a skill.

## Confirmed Decisions

1. **Auto-activation for `claude-desktop-self`:** Yes, under Section 7.2 rules.
2. **Raw message retention:** Keep raw message text for 30 days (`RAW_INPUT_RETENTION_DAYS=30`).
3. **Sensitive categories:** Always capture sensitive facts into quarantine automatically (`sensitive: true` always quarantines).
4. **Embedding provider:** Anthropic (extraction/judge) + Voyage AI `voyage-3-lite` (512 dims).

---

## 0. The problem

Cairn stores and governs memories well. It does not gather them. Three things combine to make it feel like a skill with a database:

1. **Capture is manual.** A write happens only when the user asks for one ("save to cairn"). Claude Desktop does not send chat events to MCP servers, so nothing else triggers a write.
2. **Explicit saves land in quarantine.** The audit's eval shows that on the default `assistant` key (`max_trust=low`), 100% of legitimate writes are quarantined until a human approves them in the console. A user who explicitly asks to save something then has to approve it again, which reads as pointless.
3. **Extraction is fake in production.** Render runs with `LLM_PROVIDER=fake`, so "extraction" is sentence splitting and embeddings are stubs. Even a successful save does not produce structured facts, and semantic search (including the 0.70 supersession threshold) has never been checked against real embeddings.

The fix has three parts: a real model on Render (Section 5), automatic capture from conversations (Section 4), and a trust policy for self-captured facts that makes automatic capture safe (Section 7).

---

## 1. The honest case for Cairn

A skill can write a note to a file when asked. Cairn's advantages are real, but they only show up once capture is automatic:

- **One memory across clients.** Any MCP client (Claude Desktop, Claude Code, Cursor) reads the same store. A skill lives inside one app.
- **Governed writes.** Untrusted or instruction-like text is quarantined (T1 to T3). Facts from pasted documents or web content do not become active without review.
- **Contradictions resolve.** "Lives in Bhopal" followed by "moved to Pune" should supersede the old fact instead of storing both (S1 to S3, improved in 6.3).
- **Provenance and forget.** Every memory records its source, and forget is bounded and actually removes data (T8).

Claude already has built-in memory on claude.ai. Cairn's case against it is portability, control, and auditability, not that Claude has no memory. Product copy should say that, and should not pitch Cairn as a better save button.

---

## 2. Current state (from the audit)

| Area | Current | Why it matters |
|---|---|---|
| Capture | Explicit only | User must ask every time |
| Default trust for `assistant` key | `max_trust=low` | Every legitimate write waits for approval |
| Extraction (Render) | `LLM_PROVIDER=fake` | No structured facts |
| Embeddings (Render) | Stub | Semantic search and the 0.70 threshold are unvalidated |
| Trusted mode (`max_trust=medium`) | 4 of 8 live declarative falsehoods activated | Automatic capture increases exposure |
| Claude Desktop | Not tested | The main target client is unverified |
| Claude Code CLI | Connected to Render and tested | Working reference |
| Secrets | DB URL with password pasted into chat during setup | Rotate |

---

## 3. Target behavior (acceptance scenario)

This must pass end to end before Phase 2 is marked done.

1. Open a new Claude Desktop chat with no special instructions. Say: "I moved to Pune last month." Do not mention Cairn.
2. Within about a minute, the fact appears in the Cairn console as an activated memory, labeled with source `claude_desktop`, linked to that conversation and date.
3. Open another new chat. Ask: "Where am I based?" Claude searches Cairn first and answers Pune, with no instruction from the user.
4. Say: "I've moved to Jaipur now." The Pune fact is superseded (shown as history), not duplicated.
5. Open Claude Code CLI on the same key and ask the same question. It returns Jaipur.

---

## 4. Capture channels

There are three channels. Live capture is the main path. Backfill covers what live capture misses. Explicit save stays as an override.

### 4.1 Live capture from Claude Desktop (one-time setup, no code)

Claude Desktop does not send chat events to MCP servers, so the model has to make the call on each relevant turn. Put the rule in the personal preferences field in Settings (Settings -> Personal preferences; some versions call it user preferences), not in a skill. Personal preferences apply to every chat. A skill only loads when its description matches the request, so it would miss most conversations.

### 4.2 Backfill from the account data export

Implement `scripts/import_claude_export.py`:

- Read `conversations.json` from the export zip without extracting the whole archive.
- Process only human-sender messages. Assistant messages are excluded.
- Skip messages over 4,000 characters and count them. Print the count at the end.
- Be idempotent. The source key is `export:<conversation_uuid>:<message_uuid>`.
- Send to the existing ingest API in batches of 20. The script must not touch the database directly.
- Support `--dry-run`.
- Backfilled facts go to quarantine by default (7.2). Bulk approval is a console feature (Section 9).
- The script never deletes the export.

### 4.3 Explicit save (keep)

The current "save to cairn" path stays. When it is made from Claude Desktop, the ingest tool treats it as strong intent: origin is `typed_by_user`, the request uses the self-capture key (7.2), and eligible facts activate under the same rules as live capture.

---

## 5. Render: real extraction and embedding models

- **Extraction:** Anthropic API with a Haiku-class model (`EXTRACTION_MODEL=claude-haiku-4-5`, configurable).
- **Embeddings:** Voyage AI `voyage-3-lite` (`EMBEDDING_DIM=512`).
- **Migration:** Migrate vector column to 512 dimensions and fail loudly at startup if `EMBEDDING_DIM` mismatches schema or model output.
- **`/healthz`:** Report active providers by name only (never keys or key prefixes).
- **Cost/abuse controls:** `EXTRACTION_DAILY_CAP_PER_KEY` (over-cap stored as `pending_extraction`), cap output tokens (`EXTRACTION_MAX_OUTPUT_TOKENS=800`), run extraction in DB-backed queue.

---

## 6. Extraction pipeline changes

- **6.1 Structured extraction:** JSON only with `text`, `kind`, `attribute`, `confidence`, `sensitive`, `evidence`. Strict validation, drop invalid candidates, log exception class name only (T10). Temperature 0. Max 10 candidates per message.
- **6.2 Evidence check:** Candidate `evidence` must appear in the submitted message after normalization (NFKC, Cf-stripped, lowercased, whitespace collapsed). Unmatched candidates are dropped.
- **6.3 Attribute-based supersession:** Check `(subject, attribute)` first for single-valued attributes (`location`, `employer`, `school`) and candidate discovery; similarity fallback for `other`. Re-validate thresholds 0.60, 0.70, 0.80.
- **6.4 Async ingest:** `202` with job ID, DB-backed queue (`status`, `attempts`, `next_attempt_at`, `last_error`), max 5 attempts with backoff.
- **6.5 Idempotency:** `source_key` unique per `(key_id, source_key)`.

---

## 7. Trust policy for self-captured facts

- **7.1 `self_chat` source class**
- **7.2 `assistant` (`max_trust=low`), `claude-desktop-self` (`self_chat`, `max_trust=medium`)**
- **7.3 Evidence + origin enforcement**
- **7.4 Sensitive facts always quarantine**

---

## 8. MCP tools and descriptions

- `ingest(text, origin, source, conversation_id, message_id)`
- `search(q, container_tag, limit)` with proactive description and date/source metadata
- `get_profile`, `forget_memory`

---

## 9. Console improvements

- "What Cairn knows about you" page grouped by attribute with edit/forget.
- Review queue grouped by source & conversation with batch approval + preview of first 20 items.
- Activity summary & active provider names.
- Supersession history.

---

## 10. Remaining audit items

1. Rotate Render DB password (user action).
2. Clean README em-dashes and update verification/hosted-mode docs.
3. Re-encode `console-bg.mp4` under 10 MB.
4. Ensure PDFs aren't left untracked.
5. Persistent DB-backed rate limits across workers.
6. Per-user `session_version` for revoking `cairn_session` cookies.
