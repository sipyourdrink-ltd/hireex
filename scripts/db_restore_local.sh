#!/usr/bin/env bash
set -euo pipefail

# Restore latest cloud backup into local Supabase Postgres running on 127.0.0.1:54322
# - Expects plain SQL backups created by `./run.sh backup` in `backups/backup_*.sql`
# - Idempotent: drops and recreates public schema before applying backup

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="${SCRIPT_DIR%/scripts}"
cd "$PROJECT_ROOT"

DB_HOST="127.0.0.1"
DB_PORT="54322"
DB_USER="postgres"
DB_NAME="postgres"
DB_PASSWORD="postgres"
CONTAINER_NAME="hireex_supabase_db"

log() { echo -e "[db-restore] $*"; }
fail() { echo -e "[db-restore] ERROR: $*" >&2; exit 1; }

# Ensure backup exists
LATEST_BACKUP=$(ls -t backups/backup_*.sql 2>/dev/null | head -n 1 || true)
if [[ -z "${LATEST_BACKUP}" ]]; then
  fail "No backup file found. Run ./run.sh backup first."
fi
log "Using backup: ${LATEST_BACKUP} ($(du -h "${LATEST_BACKUP}" | cut -f1))"

# Verify container or host is reachable
if ! command -v psql >/dev/null 2>&1; then
  fail "psql not found. Please install PostgreSQL client (psql)."
fi

# Wait for local DB to be healthy
log "Checking local DB availability at ${DB_HOST}:${DB_PORT}..."
ATTEMPTS=0
until PGPASSWORD="${DB_PASSWORD}" psql -h "${DB_HOST}" -p "${DB_PORT}" -U "${DB_USER}" -d "${DB_NAME}" -c "SELECT 1;" >/dev/null 2>&1; do
  ATTEMPTS=$((ATTEMPTS+1))
  if [[ $ATTEMPTS -gt 20 ]]; then
    fail "Local DB not reachable. Ensure Docker is running and container is healthy."
  fi
  sleep 1
done
log "Local DB is reachable. Proceeding with restore."

# Drop and recreate public schema to keep restores idempotent
log "Resetting public schema..."
PGPASSWORD="${DB_PASSWORD}" psql -v ON_ERROR_STOP=1 \
  -h "${DB_HOST}" -p "${DB_PORT}" -U "${DB_USER}" -d "${DB_NAME}" <<'SQL'
DO $$
BEGIN
  PERFORM 1 FROM pg_namespace WHERE nspname = 'public';
  IF FOUND THEN
    EXECUTE 'DROP SCHEMA public CASCADE';
  END IF;
  EXECUTE 'CREATE SCHEMA public';
  EXECUTE 'GRANT ALL ON SCHEMA public TO postgres';
  EXECUTE 'GRANT ALL ON SCHEMA public TO public';
END$$;
SQL

# Apply backup
log "Restoring backup into ${DB_NAME}... (this may take a while)"
PGPASSWORD="${DB_PASSWORD}" psql -v ON_ERROR_STOP=1 \
  -h "${DB_HOST}" -p "${DB_PORT}" -U "${DB_USER}" -d "${DB_NAME}" -f "${LATEST_BACKUP}"

# Post-restore verification
log "Verifying restore..."
PGPASSWORD="${DB_PASSWORD}" psql -h "${DB_HOST}" -p "${DB_PORT}" -U "${DB_USER}" -d "${DB_NAME}" -c "\dt" | sed '1,3d' || true

# Sample counts (best-effort)
if PGPASSWORD="${DB_PASSWORD}" psql -h "${DB_HOST}" -p "${DB_PORT}" -U "${DB_USER}" -d "${DB_NAME}" -c "SELECT 1 FROM information_schema.tables WHERE table_name='job_listings';" | grep -q 1; then
  COUNT=$(PGPASSWORD="${DB_PASSWORD}" psql -t -A -h "${DB_HOST}" -p "${DB_PORT}" -U "${DB_USER}" -d "${DB_NAME}" -c "SELECT COUNT(*) FROM job_listings;" || echo "?")
  log "job_listings rows: ${COUNT}"
fi

log "Restore completed successfully."

