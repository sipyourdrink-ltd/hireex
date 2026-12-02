# Getting started

HireEx is a self-hosted, multi-user web app. This guide covers both signing up as an end user of a deployment and setting up a fresh development environment.

---

## For end users: Sign up on your deployment

1. **Open your deployment's URL** (for example `https://app.example.com`) and click "Sign up".
2. **Enter your email** and click the magic-link button. Check your inbox for the GoTrue authentication link (sent via Resend).
3. **Click the link** to confirm your email and create your account. You're on the Free tier by default.
4. **Configure your profile:**
   - Open `/settings` on your deployment.
   - Add an OpenRouter API key (free tier available at [openrouter.ai](https://openrouter.ai)) or bring your own provider (BYOK).
   - Set your archetype, job sources, and scoring preferences.
5. **Upload your resume** on the dashboard and start the pipeline. The app will fetch job postings, score them against your profile, and show results in real time.
6. **Upgrade to Plus or Pro** at any time via Lemon Squeezy (billing gateway) for higher API call limits and longer data retention.

---

## For developers: Local setup

### Prerequisites

- **Docker** and **Docker Compose** (v2+). Verify: `docker --version && docker compose version`.
- **uv** (Python package manager). Install from [astral.sh/uv](https://astral.sh/uv).
- **Node.js** (v18+) for the web frontend.
- **Python 3.11+** for the API and workers.

### Quick start

```bash
# Clone the repository
git clone <repo> rebirth && cd rebirth

# Run the quickstart script (pulls prebuilt images, boots stack)
./scripts/quickstart.sh
```

After ~30 seconds, the stack is live:

- **Web dashboard:** http://localhost:3000
- **API docs:** http://localhost:8000/docs
- **Health check:** curl http://localhost:8000/health

Next steps:

1. Open http://localhost:3000/settings
2. Paste an OpenRouter API key (or BYOK provider details)
3. Click "Start pipeline" on the dashboard

### Manual setup (no quickstart script)

If you prefer to build and run components yourself:

#### 1. Environment

```bash
cp .env.example .env
# Edit .env and set real values:
#   OPENROUTER_API_KEY
#   HIREEX_AUTH__JWT_SECRET (generate with: openssl rand -base64 64)
#   Database and Redis URLs (compose will boot them at defaults)
#   Resend SMTP credentials (for transactional email)
#   GoTrue JWT secret (must match API)
```

#### 2. Database & Redis

```bash
# Start services in the background
docker compose up -d db redis
```

Wait for health checks to pass:

```bash
docker compose ps  # both services should show "healthy"
```

#### 3. API

```bash
# Install dependencies
uv sync

# Run migrations
alembic upgrade head

# Start the API server
python -m uvicorn api.main:app --host 0.0.0.0 --port 8000 --reload
```

The API is now at http://localhost:8000. Visit http://localhost:8000/docs for the OpenAPI console.

#### 4. Worker (optional, for async scoring)

In a new terminal:

```bash
python -m prefect.cli prefect server start
# In another terminal:
python -c "from flows.score import score_batch; score_batch(batch_size=25)"
```

#### 5. Web frontend

In a new terminal:

```bash
cd web
npm install
npm run dev
```

The web app is now at http://localhost:3000.

### Production-like deployment

For staging or self-hosted setups, use the full compose stack:

```bash
docker compose up -d
# Wait for api healthcheck
sleep 10
curl http://localhost:8000/health
```

All services (postgres, redis, api, web, auth via GoTrue) will be running.

### Common tasks

**Check logs:**

```bash
# Using manage.py (production VPS)
python scripts/manage.py -a logs --service api --lines 100

# Local dev (docker compose)
docker compose logs -f api
```

**Run database queries:**

```bash
# Via manage.py (production)
python scripts/manage.py -a db-query --sql "SELECT count(*) FROM users"

# Local dev (docker)
docker compose exec db psql -U hireex -d hireex -c "SELECT count(*) FROM users"
```

**Restart services:**

```bash
docker compose restart api
docker compose down && docker compose up -d  # full reset
```

**Access psql shell (local):**

```bash
docker compose exec db psql -U hireex -d hireex
```

**Wipe volumes (nuke all data):**

```bash
docker compose down -v
```

---

## Configuration reference

See [docs/configuration.md](configuration.md) for:

- All `HIREEX_*` environment variables
- Per-user settings stored in the `user_settings` table
- Admin-level configuration via `app_settings`
- Feature flags and gates

---

## Troubleshooting

**"API is not responding"**

1. Check that Postgres and Redis are healthy: `docker compose ps`
2. Verify the database connection: `docker compose logs api | grep -i database`
3. Run migrations if fresh: `docker compose exec api alembic upgrade head`

**"Email magic link not arriving"**

1. Confirm Resend credentials in `.env`: `RESEND_SMTP_PASS_HIREEX` must match the account key
2. Check GoTrue logs: `docker compose logs auth`
3. Verify the sender address: `RESEND_SMTP_FROM_HIREEX` must be an address on a domain verified in your Resend account (e.g. `no-reply@example.com`)

**"Scoring fails with LLM error"**

1. Verify OpenRouter key is valid: try [openrouter.ai/keys](https://openrouter.ai/keys)
2. Check rate limits: `curl -H "Authorization: Bearer <key>" https://openrouter.ai/api/v1/models | jq '.[]' | head`
3. Review logs: `docker compose logs api | grep -i "openrouter\|scoring"`

---

## Next steps

- Read [docs/configuration.md](configuration.md) for full env var and setting reference
- Review [docs/privacy-and-data.md](privacy-and-data.md) for data handling and retention
- Check [docs/operations/github-secrets.md](operations/github-secrets.md) for production secret rotation
