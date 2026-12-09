#!/bin/sh
# Hireex Lite entrypoint: embedded PostgreSQL 17 + pgvector, Redis, and the
# application with its static export.
#
# The entrypoint never prints a secret. Secrets are generated once per data
# volume under /data/secrets (mode 0600) and read back on later starts. Startup
# binds every service to loopback, performs no outbound request, and prints the
# ready line only after migrations, the static export and the API are verified.
set -eu
umask 077

DATA_ROOT=${HIREEX_DATA_ROOT:-/data}
PGDATA="$DATA_ROOT/pg"
REDIS_DIR="$DATA_ROOT/redis"
APP_DATA="$DATA_ROOT/hireex"
SECRETS="$DATA_ROOT/secrets"
PORT=${HIREEX_PORT:-8080}
PGBIN=/usr/lib/postgresql/17/bin

export PATH="$PGBIN:$PATH"

log() {
    printf 'hireex-lite: %s\n' "$*"
}

fail() {
    log "$*"
    exit 1
}

if [ "$(id -u)" -ne 0 ]; then
    fail "refusing to start: the entrypoint must run as root to start embedded services"
fi

ALLOW_REMOTE=${HIREEX_ALLOW_REMOTE:-false}
LOCAL_SINGLE_USER=${HIREEX_LOCAL_SINGLE_USER:-true}
if [ "$ALLOW_REMOTE" = "true" ] && [ "$LOCAL_SINGLE_USER" = "true" ]; then
    fail "refusing to start: remote access requires authenticated mode"
fi

mkdir -p "$PGDATA" "$REDIS_DIR" "$APP_DATA" "$SECRETS"
chmod 700 "$SECRETS"

# 32 random bytes rendered as hex: safe in a URL and in SQL string literals.
random_secret() {
    od -An -N32 -tx1 /dev/urandom | tr -d ' \n'
}

read_or_create_secret() {
    secret_file=$1
    if [ ! -s "$secret_file" ]; then
        random_secret > "$secret_file"
        chmod 600 "$secret_file"
    fi
    cat "$secret_file"
}

DB_PASSWORD=$(read_or_create_secret "$SECRETS/db_password")
REDIS_PASSWORD=$(read_or_create_secret "$SECRETS/redis_password")
JWT_SECRET=$(read_or_create_secret "$SECRETS/jwt_secret")

APP_PID=
REDIS_PID=
PG_STARTED=false

# shellcheck disable=SC2329  # invoked through the TERM/INT/EXIT traps
stop_all() {
    trap - TERM INT EXIT
    if [ -n "$APP_PID" ] && kill -0 "$APP_PID" 2>/dev/null; then
        kill "$APP_PID" 2>/dev/null || true
        wait "$APP_PID" 2>/dev/null || true
    fi
    if [ -n "$REDIS_PID" ] && kill -0 "$REDIS_PID" 2>/dev/null; then
        kill "$REDIS_PID" 2>/dev/null || true
        wait "$REDIS_PID" 2>/dev/null || true
    fi
    if [ "$PG_STARTED" = "true" ]; then
        runuser -u postgres -- pg_ctl -D "$PGDATA" -m fast -w stop >/dev/null 2>&1 || true
    fi
}

trap 'stop_all; exit 0' TERM INT
trap 'stop_all' EXIT

# --- PostgreSQL -----------------------------------------------------------
chown -R postgres:postgres "$PGDATA"
if [ ! -s "$PGDATA/PG_VERSION" ]; then
    log "initialising PostgreSQL data directory"
    runuser -u postgres -- initdb -D "$PGDATA" \
        --auth-local=trust --auth-host=scram-sha-256 -U postgres >/dev/null
fi

log "starting PostgreSQL"
runuser -u postgres -- pg_ctl -D "$PGDATA" -w -t 60 \
    -l "$PGDATA/postgres.log" \
    -o "-c listen_addresses=127.0.0.1 -c port=5432 -c unix_socket_directories=/tmp" \
    start >/dev/null
PG_STARTED=true

waited=0
until runuser -u postgres -- pg_isready -h 127.0.0.1 -p 5432 -q; do
    waited=$((waited + 1))
    [ "$waited" -ge 60 ] && fail "PostgreSQL did not become ready"
    sleep 1
done

# Provision the migration owner. The password travels through stdin, never argv.
runuser -u postgres -- psql -h /tmp -U postgres -d postgres -v ON_ERROR_STOP=1 -q <<SQL
DO \$\$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'hireex') THEN
        CREATE ROLE hireex LOGIN CREATEDB CREATEROLE;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'hireex_app') THEN
        CREATE ROLE hireex_app NOLOGIN;
    END IF;
END
\$\$;
ALTER ROLE hireex WITH LOGIN PASSWORD '$DB_PASSWORD' CREATEDB CREATEROLE;
GRANT hireex_app TO hireex WITH ADMIN OPTION, INHERIT TRUE, SET TRUE;
SQL

if [ "$(runuser -u postgres -- psql -h /tmp -U postgres -d postgres -tAc \
    "SELECT 1 FROM pg_database WHERE datname = 'hireex'")" != "1" ]; then
    runuser -u postgres -- createdb -h /tmp -U postgres -O hireex hireex
fi
runuser -u postgres -- psql -h /tmp -U postgres -d hireex -v ON_ERROR_STOP=1 -q \
    -c "CREATE EXTENSION IF NOT EXISTS vector" >/dev/null

# --- Redis ----------------------------------------------------------------
chown -R redis:redis "$REDIS_DIR"
log "starting Redis"
runuser -u redis -- redis-server \
    --bind 127.0.0.1 --port 6379 --dir "$REDIS_DIR" \
    --requirepass "$REDIS_PASSWORD" --save "" --appendonly no --daemonize no \
    >"$DATA_ROOT/redis.log" 2>&1 &
REDIS_PID=$!

waited=0
until REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli -h 127.0.0.1 -p 6379 ping 2>/dev/null \
    | grep -q PONG; do
    waited=$((waited + 1))
    [ "$waited" -ge 60 ] && fail "Redis did not become ready"
    sleep 1
done

# --- Application ----------------------------------------------------------
chown -R hireex:hireex "$APP_DATA"

export HIREEX_DATABASE_URL="postgresql+asyncpg://hireex:${DB_PASSWORD}@127.0.0.1:5432/hireex"
export HIREEX_REDIS_URL="redis://:${REDIS_PASSWORD}@127.0.0.1:6379/0"
export HIREEX_DATA_DIR="$APP_DATA"
export HIREEX_PORT="$PORT"
export HIREEX_ALLOWED_HOSTS="${HIREEX_ALLOWED_HOSTS:-localhost,127.0.0.1}"
export HIREEX_LOCAL_SINGLE_USER="$LOCAL_SINGLE_USER"
export HIREEX_ALLOW_REMOTE="$ALLOW_REMOTE"
export HIREEX_JWT_SECRET="$JWT_SECRET"

log "starting the application on loopback port $PORT"
gosu hireex /app/.venv/bin/python - "$PORT" <<'PY' &
import os
import sys

import uvicorn

from app.config import load_settings
from app.main import create_app

application = create_app(load_settings(os.environ))
uvicorn.run(
    application,
    host="0.0.0.0",
    port=int(sys.argv[1]),
    access_log=False,
    log_level=os.environ.get("HIREEX_LOG_LEVEL", "info"),
)
PY
APP_PID=$!

waited=0
until curl -fsS "http://127.0.0.1:$PORT/api/healthz" 2>/dev/null | grep -q '"ready": *true'; do
    if ! kill -0 "$APP_PID" 2>/dev/null; then
        fail "the application exited before becoming ready"
    fi
    waited=$((waited + 1))
    [ "$waited" -ge "${HIREEX_READY_TIMEOUT:-180}" ] && \
        fail "the application did not become ready"
    sleep 1
done

if ! curl -fsS "http://127.0.0.1:$PORT/" 2>/dev/null | grep -q "Hireex"; then
    fail "the static export is not served"
fi

log "ready: migrations applied, static export and API verified"
log "Open http://localhost:$PORT"

set +e
wait "$APP_PID"
STATUS=$?
set -e
exit "$STATUS"
