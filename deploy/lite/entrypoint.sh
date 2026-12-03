#!/usr/bin/env bash
# HireEx container entrypoint.
#
# Lite mode (HIREEX_DATABASE__URL unset): start PostgreSQL (+ pgvector) and,
# unless REDIS_URL is set, Redis inside the container, both on 127.0.0.1
# only; keep all state under $HIREEX_DATA_DIR (a named volume); run the
# migrations; serve the API under /api and the bundled web export at / for
# one local user with no login. With HIREEX_DATABASE__URL set, no embedded
# service starts and the API keeps its routes at the root.
#
# Secrets are generated on first start and stored in the data volume
# ($HIREEX_DATA_DIR/secrets, mode 600); none ships with the image.
#
# When the API answers /healthz this script prints exactly one line:
#   Open http://localhost:<port>
# <port> is HIREEX_PORT (default 8080); publish it on the same host port.
set -euo pipefail

PORT="${HIREEX_PORT:-8080}"
DATA="${HIREEX_DATA_DIR:-/data}"
PG_BIN=/usr/lib/postgresql/17/bin
PG_DATA="$DATA/postgres"
PG_SOCK="$DATA/run"
APP_USER=hireex

as_app() { HOME=/home/hireex setpriv --reuid="$APP_USER" --regid="$APP_USER" --init-groups -- "$@"; }
as_pg() { HOME=/var/lib/postgresql setpriv --reuid=postgres --regid=postgres --init-groups -- "$@"; }

secret() {
    # Print the secret named $1, generating it on first use.
    local file="$DATA/secrets/$1"
    if [ ! -s "$file" ]; then
        install -d -m 700 "$DATA/secrets"
        python -c 'import secrets; print(secrets.token_urlsafe(32))' >"$file"
        chmod 600 "$file"
    fi
    cat "$file"
}

start_postgres() {
    install -d -m 700 -o postgres -g postgres "$PG_DATA" "$PG_SOCK"
    if [ ! -s "$PG_DATA/PG_VERSION" ]; then
        local pwfile
        pwfile="$(mktemp)"
        secret db_password >"$pwfile"
        chown postgres "$pwfile"
        # Unix socket: trust, but the socket directory is postgres-only (700).
        # TCP: 127.0.0.1 only, password required.
        as_pg "$PG_BIN/initdb" -D "$PG_DATA" -U hireex --pwfile="$pwfile" \
            --auth-local=trust --auth-host=scram-sha-256 -E UTF8 >/dev/null
        rm -f "$pwfile"
    fi
    as_pg "$PG_BIN/pg_ctl" -D "$PG_DATA" -w -t 60 -l "$PG_DATA/server.log" \
        -o "-c listen_addresses=127.0.0.1 -c port=5432 -k $PG_SOCK" start >/dev/null
    if ! as_pg psql -h "$PG_SOCK" -U hireex -d postgres -tAc \
        "SELECT 1 FROM pg_database WHERE datname = 'hireex'" | grep -q 1; then
        as_pg psql -h "$PG_SOCK" -U hireex -d postgres -qc "CREATE DATABASE hireex" >/dev/null
    fi
    export HIREEX_DATABASE__URL="postgresql+asyncpg://hireex:$(secret db_password)@127.0.0.1:5432/hireex"
}

stop_postgres() {
    if [ -s "$PG_DATA/postmaster.pid" ]; then
        as_pg "$PG_BIN/pg_ctl" -D "$PG_DATA" -m fast -w stop >/dev/null || true
    fi
}

start_redis() {
    # Cache, rate-limit counters and locks only; nothing durable lives here.
    as_app redis-server --bind 127.0.0.1 --port 6379 --protected-mode yes \
        --save "" --appendonly no --daemonize yes --dir /tmp \
        --logfile "$DATA/state/redis.log"
    export REDIS_URL="redis://127.0.0.1:6379/0"
}

stop_redis() {
    if [ "${EMBEDDED_REDIS:-0}" = 1 ]; then
        redis-cli -h 127.0.0.1 -p 6379 shutdown nosave >/dev/null 2>&1 || true
    fi
}

install -d -m 755 "$DATA"
install -d -m 755 -o "$APP_USER" -g "$APP_USER" "$DATA/users" "$DATA/state"
# Per-user files and run state live in the volume.
ln -sfn "$DATA/users" /app/users
ln -sfn "$DATA/state" /app/.hireex

# A command given to the container (e.g. the discovery worker service in
# docker-compose.yml) runs instead of the API, as the app user, against the
# external database it is configured with. Lite mode needs no command.
if [ "$#" -gt 0 ]; then
    if [ -z "${HIREEX_DATABASE__URL:-}" ]; then
        echo "A container command needs HIREEX_DATABASE__URL (an external database)." >&2
        exit 1
    fi
    exec env HOME=/home/hireex setpriv --reuid="$APP_USER" --regid="$APP_USER" --init-groups -- "$@"
fi

if [ -z "${HIREEX_DATABASE__URL:-}" ]; then
    export HIREEX_LITE=1
    export HIREEX_AUTH__LOCAL_SINGLE_USER="${HIREEX_AUTH__LOCAL_SINGLE_USER:-true}"
    export HIREEX_AUTH__DEFAULT_USER="${HIREEX_AUTH__DEFAULT_USER:-owner@localhost}"
    export HIREEX_AUTH__COOKIE_SECURE="${HIREEX_AUTH__COOKIE_SECURE:-false}"
    export HIREEX_WEB__PUBLIC_ORIGIN="${HIREEX_WEB__PUBLIC_ORIGIN:-http://localhost:$PORT}"
    # Remote or LAN access is an explicit opt-in and needs login: the
    # no-login single-user mode never leaves this machine.
    case "${HIREEX_AUTH__ALLOW_REMOTE:-false}" in
        1 | true | TRUE | True | yes)
            if [ "$HIREEX_AUTH__LOCAL_SINGLE_USER" = "true" ]; then
                echo "HIREEX_AUTH__ALLOW_REMOTE needs login. Set HIREEX_AUTH__LOCAL_SINGLE_USER=false and configure the auth service, or keep the loopback-only default." >&2
                exit 1
            fi
            ;;
    esac
    start_postgres
    trap stop_postgres EXIT
fi
EMBEDDED_REDIS=0
if [ -z "${REDIS_URL:-}" ]; then
    EMBEDDED_REDIS=1
    start_redis
fi
trap 'stop_redis; stop_postgres' EXIT

(cd /app && as_app alembic upgrade head) >"$DATA/migrations.log" 2>&1 || {
    echo "Database migration failed; see $DATA/migrations.log" >&2
    tail -n 40 "$DATA/migrations.log" >&2
    exit 1
}

# Lite mode serves one process on one port: the API under /api and the web
# export (if the image carries one) at / (api/single.py). With external
# services the API keeps its routes at the root (api/main.py).
if [ "${HIREEX_LITE:-0}" = 1 ]; then
    APP_MODULE=api.single:app
    READY_PATH=/api/healthz
else
    APP_MODULE=api.main:app
    READY_PATH=/healthz
fi
as_app uvicorn "$APP_MODULE" --host 0.0.0.0 --port "$PORT" &
APP_PID=$!
STOPPING=0
trap 'STOPPING=1; kill -TERM "$APP_PID" 2>/dev/null || true' TERM INT

for _ in $(seq 1 120); do
    if python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:$PORT$READY_PATH', timeout=2).status == 200 else 1)" 2>/dev/null; then
        echo "Open http://localhost:$PORT"
        break
    fi
    if ! kill -0 "$APP_PID" 2>/dev/null; then
        break
    fi
    sleep 1
done

set +e
wait "$APP_PID"
status=$?
# A TERM/INT trap interrupts the first wait; wait again for a clean exit.
if kill -0 "$APP_PID" 2>/dev/null; then
    wait "$APP_PID"
    status=$?
fi
# `docker stop` is a requested, clean shutdown: report 0, not 143.
if [ "$STOPPING" = 1 ] && { [ "$status" = 0 ] || [ "$status" = 143 ]; }; then
    status=0
fi
exit "$status"
