#!/usr/bin/env bash
# HireEx backend — one command.
#
# Idempotent: docker-compose up + wait for Postgres + alembic + uvicorn.
# First run also bootstraps tables via SQLModel (since the repo has no
# initial-schema migration — only ticket-200 onwards).
#
# Open in a terminal: `./scripts/run_back.sh`
# Stop with Ctrl+C; containers keep running (stop with `docker compose down`).

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

POSTGRES_CONTAINER="${POSTGRES_CONTAINER:-hireex-db}"
POSTGRES_USER="${POSTGRES_USER:-postgres}"
POSTGRES_DB="${POSTGRES_DB:-postgres}"
WAIT_TIMEOUT_SECONDS="${WAIT_TIMEOUT_SECONDS:-60}"
API_HOST="${API_HOST:-127.0.0.1}"
API_PORT="${API_PORT:-8000}"

echo "==> [1/5] docker compose up -d (db, redis)"
docker compose up -d db redis

echo "==> [2/5] waiting for postgres (${WAIT_TIMEOUT_SECONDS}s timeout)"
for i in $(seq 1 "${WAIT_TIMEOUT_SECONDS}"); do
  if docker compose exec -T db pg_isready -U "${POSTGRES_USER}" >/dev/null 2>&1; then
    echo "    postgres ready"
    break
  fi
  if [ "${i}" -eq "${WAIT_TIMEOUT_SECONDS}" ]; then
    echo "    postgres did not become ready in ${WAIT_TIMEOUT_SECONDS}s" >&2
    exit 1
  fi
  sleep 1
done

echo "==> [3/5] bootstrap schema"
HAS_ALEMBIC=$(docker compose exec -T db psql -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" -tAc \
  "SELECT to_regclass('public.alembic_version') IS NOT NULL" 2>/dev/null | tr -d '[:space:]' || echo "")
HAS_JOBS=$(docker compose exec -T db psql -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" -tAc \
  "SELECT to_regclass('public.job_listings') IS NOT NULL" 2>/dev/null | tr -d '[:space:]' || echo "")

if [ "${HAS_ALEMBIC}" = "t" ]; then
  echo "    alembic_version table present — running upgrade head"
  uv run alembic upgrade head
elif [ "${HAS_JOBS}" = "t" ]; then
  echo "    job_listings exists but no alembic_version — stamping head"
  uv run alembic stamp head
else
  echo "    fresh DB — creating schema from SQLModel metadata + stamping alembic head"
  uv run python scripts/init_db.py --create-tables
  uv run alembic stamp head
fi

echo "==> [4/5] ensure .env + OPENROUTER_API_KEY readable"
if ! grep -q '^OPENROUTER_API_KEY=' .env 2>/dev/null; then
  echo "    WARN: OPENROUTER_API_KEY not set in .env — scoring will fail until you add it" >&2
fi

echo "==> [5/5] uvicorn api.main:app on ${API_HOST}:${API_PORT} (reload ON)"
echo "         http://${API_HOST}:${API_PORT}/docs"
echo ""
exec uv run uvicorn api.main:app --host "${API_HOST}" --port "${API_PORT}" --reload
