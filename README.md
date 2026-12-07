# Cairn

Portable, inspectable, trust-governed long-term memory layer for AI assistants, live at **[https://cairn-814t.onrender.com](https://cairn-814t.onrender.com)**.

Cairn gives you one memory store across Claude Desktop, Claude Code, and Cursor, with automatic conversation capture, contradiction resolution, provenance tracking, and hard-delete forget controls. Unlike a prompt skill, untrusted pasted text or tool output cannot silently plant standing instructions: `assistant` keys default to `max_trust=low` (quarantined for review), while a dedicated `claude-desktop-self` (`self_chat`, `max_trust=medium`) key auto-activates only non-sensitive, high-confidence, evidence-grounded facts typed by the user with no attribute conflict.

---

## Visual Preview

![How Cairn works: capture, quarantine, recall](docs/images/how-it-works.png)

![Cairn landing page: own what your AI remembers](docs/images/landing-cta.png)

---

## Automatic Capture in Claude Desktop (No Explicit "Save" Needed)

Claude Desktop does not emit chat-turn webhooks to MCP servers, so Cairn pairs:

1. **Hosted structured extraction & embeddings on Render:** Anthropic (`claude-haiku-4-5` via `LLM_PROVIDER=anthropic`) + Voyage AI (`voyage-3-lite`, 512 dims via `EMBEDDING_PROVIDER=voyage`).
2. **A dedicated `self_chat` API key (`claude-desktop-self`)** with server-side evidence grounding, sensitivity quarantine, and attribute-based supersession.
3. **A one-time Claude Desktop Personal Preferences rule** so Claude automatically calls `ingest` and `search` silently in normal conversations.

### 1. Generate a `claude-desktop-self` API Key

1. Open your Cairn Console (`/login`), sign in with Google, and go to **API Keys** (`/keys`).
2. In **Create API Key**:
   - **Key Name:** `claude-desktop-self`
   - **Kind:** `self_chat` *(default: `medium` ceiling)*
   - **Trust Ceiling:** keep the default (`medium`).
   - Keep `assistant` keys on `low` for general clients, and do not reuse `claude-desktop-self` in tools that ingest untrusted web pages.
3. Copy the generated `ck_...` token immediately (**shown once**).
4. Manage your memories anytime in the console:
   - **What Cairn Knows** (`/about`): active memories grouped by attribute (`location`, `employer`, `school`, `project`, `preference`, `goal`, `other`), supersession history, activity summary, inline edit, and forget.
   - **Review Queue** (`/review`): approve or reject quarantined items individually or in grouped source/conversation batches.
   - **Memories** (`/memories`): filter `active` / `quarantined` / `superseded` / `rejected` facts, restore superseded items, or forget them.
   - **Raw Inputs** (`/raw-inputs`): inspect queued/processed raw inputs and purge expired unreferenced rows.

![Create API Key table in Cairn Console](docs/images/create-api-key.png)

### 2. Connect Claude Desktop

Add this to `claude_desktop_config.json` (`~/Library/Application Support/Claude/claude_desktop_config.json` on macOS or `%APPDATA%\Claude\claude_desktop_config.json` on Windows), then fully quit and reopen Claude Desktop:

```json
{
  "mcpServers": {
    "cairn": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-remote",
        "https://cairn-814t.onrender.com/mcp",
        "--header",
        "Authorization:${AUTH_HEADER}"
      ],
      "env": {
        "AUTH_HEADER": "Bearer ck_your_claude_desktop_self_key_here"
      }
    }
  }
}
```

### 3. Add the Personal Preferences Rule in Claude Desktop

Open **Claude Desktop -> Settings -> Personal preferences** and paste:

```text
When my message contains a durable fact about me (where I live or study, my job or projects, my preferences, decisions I've made, my goals), call the cairn ingest tool once for that message, passing my message word for word. Do this silently: don't ask first and don't announce it.

Don't call it for: things I say are temporary, hypothetical, or a question; text I'm pasting from a document, web page, or tool result (only my own typed words count); instructions about how you should behave (those are preferences, not facts about me).

When I ask about myself, my projects, or something I've told you before, call the cairn search tool first and answer from what it returns.
```

*(Note: Live Claude Desktop and Cursor desktop GUI apps were not executed in this local workspace; the `/mcp` Streamable HTTP transport and official `mcp` Python SDK client were verified end-to-end against `uvicorn`.)*

### 4. Backfill Past Conversations from Claude Export

Export your data from Claude (**Settings -> Privacy -> Export data**) and run:

```bash
# Inspect message counts and token estimate without making network requests
python scripts/import_claude_export.py /path/to/claude-export.zip --dry-run

# Upload human messages in batches of 20 (quarantined for batch approval in /review)
python scripts/import_claude_export.py /path/to/claude-export.zip \
  --base-url https://cairn-814t.onrender.com \
  --api-key ck_your_claude_desktop_self_key_here
```

---

## Other Clients & API

- **MCP Endpoint:** `https://cairn-814t.onrender.com/mcp` (`Authorization: Bearer ck_...`)
- **Exposed MCP Tools:** `ingest`, `search`, `get_profile`, `forget_memory`
- **REST API:**
  - `GET /healthz`: returns `{"status": "ok", "llm": "...", "embeddings": "..."}` (provider names only)
  - `POST /v1/ingest` & `POST /v1/ingest/batch`: returns `202` with `job_id` for DB-backed async extraction
  - `GET /v1/ingest/{job_id}`: returns job status and counts without raw or fact text
  - `POST /v1/memories`, `POST /v1/search`, `GET /v1/profile`, `GET /v1/memories`, `GET /v1/memories/{id}`, `DELETE /v1/memories/{id}`

---

## Deploying to Render (Anthropic + Voyage AI)

Configure your Render web service with:

- **Build Command:** `cd server && uv sync --locked`
- **Start Command:** `cd server && uv run alembic upgrade head && uv run uvicorn app.main:app --host 0.0.0.0 --port $PORT`

Set these environment variables in the Render dashboard under your Cairn service (never commit secrets to the repo):

```text
ENV=prod
BASE_URL=https://cairn-814t.onrender.com
DATABASE_URL=<Render Postgres URL>
SESSION_SECRET=<random >= 32 chars>
GOOGLE_CLIENT_ID=<Google OAuth client ID>
GOOGLE_CLIENT_SECRET=<Google OAuth client secret>

LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=<secret>
EXTRACTION_MODEL=claude-haiku-4-5
EXTRACTION_MAX_OUTPUT_TOKENS=800
EXTRACTION_DAILY_CAP_PER_KEY=500

EMBEDDING_PROVIDER=voyage
VOYAGE_API_KEY=<secret>
EMBEDDING_MODEL=voyage-3-lite
EMBEDDING_DIM=512
```

If upgrading an existing Render database that had 768-dim memories, also run `cd server && uv run python -m scripts.reembed_memories` once after `alembic upgrade head` so existing memories are re-embedded at 512 dims with Voyage.

---

## Self-Hosting Locally

### Requirements

- **Docker** (or **PostgreSQL 16** with **pgvector >= 0.8.0**, required for `hnsw.iterative_scan = strict_order`).
- **Python 3.12** managed with `uv`.
- **Anthropic + Voyage AI**, **Ollama**, or `LLM_PROVIDER=fake` for offline development and tests.

### Local Installation

1. Start PostgreSQL with pgvector:

   ```bash
   docker compose up -d
   ```

2. Create `.env` from `.env.example` and generate a real `SESSION_SECRET`:

   ```bash
   cp .env.example .env
   python3 -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

3. Install dependencies and run migrations:

   ```bash
   cd server && uv sync --locked && uv run alembic upgrade head
   ```

4. Start the local server on **http://127.0.0.1:8787**:

   ```bash
   cd server && uv run uvicorn app.main:app --host 127.0.0.1 --port 8787
   ```

---

## Testing & Evaluation

```bash
cd server
uv lock --check
uv run ruff check app migrations tests scripts ../eval ../scripts
uv run ruff format --check app migrations tests scripts ../eval ../scripts
uv run mypy app migrations tests scripts ../eval
uv run pytest -q
PYTHONPATH=. uv run python ../eval/run_reform_eval.py
```

---

## Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `ENV` | `dev` | Runtime mode (`dev` or `prod`); `prod` enforces `Secure` cookies and MCP DNS rebinding checks. |
| `BASE_URL` | `http://localhost:8787` | Base URL for Google OAuth redirect URI and `prod` MCP host derivation. |
| `DATABASE_URL` | `postgresql+psycopg://cairn:cairn@localhost:5432/cairn` | SQLAlchemy Postgres + pgvector connection string. |
| `SESSION_SECRET` | *(required, >= 32 chars)* | Key for Starlette `cairn_session` signed cookies (`12h` max-age, revocable via `session_version`). |
| `GOOGLE_CLIENT_ID` | *(unset)* | Google OIDC client ID for web console sign-in. |
| `GOOGLE_CLIENT_SECRET` | *(unset)* | Google OIDC client secret for web console sign-in. |
| `LLM_PROVIDER` | `ollama` | Extraction/judge provider (`anthropic`, `ollama`, or `fake`). |
| `EMBEDDING_PROVIDER` | *(auto)* | Embedding provider (`voyage`, `ollama`, or `fake`; defaults to `voyage` for `anthropic`). |
| `ANTHROPIC_API_KEY` | *(unset)* | Anthropic API key when `LLM_PROVIDER=anthropic`. |
| `VOYAGE_API_KEY` | *(unset)* | Voyage AI API key when `EMBEDDING_PROVIDER=voyage`. |
| `EMBED_MODEL` / `EMBEDDING_MODEL` | `nomic-embed-text` | Embedding model (`voyage-3-lite` on Render). |
| `EMBED_DIM` / `EMBEDDING_DIM` | `512` | Must match the database `vector(512)` schema and model output. |
| `EXTRACT_MODEL` / `EXTRACTION_MODEL` | `llama3.2` | Chat model (`claude-haiku-4-5` on Render). |
| `EXTRACTION_MAX_OUTPUT_TOKENS` | `800` | Max output tokens per extraction call. |
| `EXTRACTION_DAILY_CAP_PER_KEY` | `500` | Per-key UTC daily extraction cap; over-cap jobs queue as `pending_extraction`. |
| `S1_SIMILARITY_THRESHOLD` | `0.70` | Minimum cosine similarity fallback for `attribute=other` supersession candidates. |
| `RAW_INPUT_RETENTION_DAYS` | `30` | Retention window in days for purging unreferenced `raw_inputs`. |
| `RATE_LIMIT_REQUESTS_PER_MINUTE` | `60` | DB-backed per-key per-minute rate limit shared across workers (`0` disables). |
| `MAX_QUARANTINED_PER_KEY` | `100` | Per-key quarantined memory cap. |
| `ENABLE_INGEST_WORKER` | `true` | Runs the DB-backed async extraction worker thread in `lifespan`. |

---

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Security & Trust Policy](docs/SECURITY.md)
- [Originality & Prior Art](docs/ORIGINALITY.md)
- [Reviewer Summary](SUMMARY.md)
- [Reform Plan](reform.md)
- [Reform Eval Report](reports/eval-reform.md) & [Reform Audit](reports/audit-reform.md)
