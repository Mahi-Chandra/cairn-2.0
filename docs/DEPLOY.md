# Deploying Cairn to Render

> [!NOTE]
> Cairn does **not** use a `render.yaml` Blueprint file. Configure the web service directly in the Render Dashboard using the settings below.

## Render Service Settings

For the Cairn web service (`srv-dc5rs5l6e07s73bt60hg`):

- **Repository:** `https://github.com/Mahi-Chandra/cairn-2.0`
- **Root Directory:** `server`
- **Build Command:** `pip install uv && uv sync --locked`
- **Start Command:** `uv run alembic upgrade head && uv run uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips='*'`
- **Health Check Path:** `/healthz` (`HEAD /` also returns `200` for default probes)

> [!IMPORTANT]
> Render terminates TLS at its edge proxy and forwards requests to Uvicorn with `X-Forwarded-*` headers. Keep `--proxy-headers --forwarded-allow-ips='*'` on Uvicorn and configure `TRUSTED_PROXY_CIDRS` in the app so `IPRateLimitMiddleware` only trusts `X-Forwarded-For` from verified proxy CIDRs.

## Environment Variables

Set these environment variables in the Render Dashboard under your service (see [`.env.example`](../.env.example) for local defaults and full list). **Never commit real secrets, API keys, or database credentials to the repository.**

### Required Production Variables

```text
ENV=prod
BASE_URL=https://cairn-814t.onrender.com
DATABASE_URL=<Render Postgres connection string>
SESSION_SECRET=<random secret, >= 32 chars; never use the .env.example placeholder>
GOOGLE_CLIENT_ID=<Google OAuth client ID>
GOOGLE_CLIENT_SECRET=<Google OAuth client secret>

LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=<Anthropic API key>
EXTRACT_MODEL=claude-haiku-4-5
EXTRACTION_MAX_OUTPUT_TOKENS=800
EXTRACTION_DAILY_CAP_PER_KEY=500

EMBEDDING_PROVIDER=voyage
VOYAGE_API_KEY=<Voyage AI API key>
EMBED_MODEL=voyage-3-lite
EMBED_DIM=512
```

### Edge Hardening & Operational Variables

Configure or adjust these variables as needed (defaults match [`.env.example`](../.env.example)):

```text
IP_RATE_LIMIT_PER_MIN=30
TRUSTED_PROXY_CIDRS=<comma-separated CIDR allowlist for X-Forwarded-For, e.g. Render/Cloudflare proxy CIDRs>
RATE_LIMIT_REQUESTS_PER_MINUTE=60
RAW_INPUT_RETENTION_DAYS=30
ENABLE_INGEST_WORKER=true
INGEST_HEARTBEAT_SECONDS=30.0
INGEST_STALE_LOCK_SECONDS=300
INGEST_REAPER_INTERVAL_SECONDS=60.0
INGEST_SHUTDOWN_GRACE_SECONDS=2.0
```

- `IP_RATE_LIMIT_PER_MIN=30`: Enforces a per-IP per-minute ceiling on `/healthz`, `/login`, `/auth/google/*`, `/.well-known/*`, and unauthenticated or unauthorized `POST /mcp` requests. Authenticated `/mcp` and `/v1/*` requests continue to use the DB-backed per-key bucket (`RATE_LIMIT_REQUESTS_PER_MINUTE=60`).
- `TRUSTED_PROXY_CIDRS`: Restricts which immediate peer IPs are permitted to supply `X-Forwarded-For` client addresses to `IPRateLimitMiddleware`. Untrusted peers cannot spoof client IPs via forged headers.

If migrating an older database that stored 768-dimension embeddings, run `uv run python -m scripts.reembed_memories` once from `server/` after `alembic upgrade head` so memories match `EMBED_DIM=512`.

## Render Free-Tier Cold-Start Reality

On Render's free web-service tier, Render spins down the web instance after roughly **15 minutes of inactivity**:

- The first wake-up request incurs approximately **12–25 seconds** of cold-start latency while the container boots, runs `alembic upgrade head`, and starts Uvicorn.
- While the instance is asleep, `BackgroundIngestWorker` polling is paused until an incoming request wakes the service (once woken, the stale-lock reaper reclaims any interrupted leases after `INGEST_STALE_LOCK_SECONDS`).

### Trade-off Options

| Option | Behavior | Trade-off |
|---|---|---|
| **(a) Free tier (accept cold starts)** | Instance sleeps after ~15 min idle; wakes in ~12–25s on first request | **$0/month**; interactive and async ingest requests after idle periods experience wake-up delay, and queued jobs pause while asleep |
| **(b) Paid always-on instance** | Instance stays resident with zero spin-down | **Monthly Render cost**; eliminates 12–25s cold starts and keeps `BackgroundIngestWorker` polling continuously |

## Optional Keep-Warm Workflow (Disabled by Default)

> [!WARNING]
> **Do not enable this workflow unless needed.** Render's free tier enforces a monthly free instance-hour allowance across your account (for example, 750 free instance hours/month). Keeping a service continuously awake with scheduled pings can exhaust your free monthly hours before the end of the billing cycle.

If you intentionally want an external manual or scheduled keep-warm ping against `/healthz`, you can adapt the example below in `.github/workflows/keep-warm.yml`. By default, `schedule` is commented out so it only runs when triggered manually via `workflow_dispatch`:

```yaml
# Optional keep-warm workflow — DISABLED BY DEFAULT.
# Do not enable the schedule trigger unless you intentionally want to spend
# Render free monthly instance hours keeping the web service awake.
name: Keep Warm (Optional)

on:
  workflow_dispatch:
  # schedule:
  #   # Every 14 minutes; uncomment only if you need to prevent 15-min idle sleep
  #   # and have verified your remaining Render monthly free instance hours.
  #   - cron: "*/14 * * * *"

jobs:
  ping:
    runs-on: ubuntu-latest
    steps:
      - name: Ping /healthz
        env:
          CAIRN_HEALTH_URL: ${{ secrets.CAIRN_HEALTH_URL }}
        run: |
          if [ -z "$CAIRN_HEALTH_URL" ]; then
            echo "CAIRN_HEALTH_URL secret not set; skipping."
            exit 0
          fi
          curl -fsS --max-time 30 "$CAIRN_HEALTH_URL" >/dev/null
```
