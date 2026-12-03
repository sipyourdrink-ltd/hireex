#!/usr/bin/env bash
# One-command dev bootstrap for HireEx.
#
# Starts the minimal docker-compose stack (Postgres + Redis), waits for
# Postgres to accept connections, applies `alembic upgrade head`, and prints
# the next useful commands.
#
# excluded-pending-rewrite: the architecture overview is removed and
# returns with the release docs.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

POSTGRES_CONTAINER="${POSTGRES_CONTAINER:-hireex-db}"
POSTGRES_USER="${POSTGRES_USER:-postgres}"
WAIT_TIMEOUT_SECONDS="${WAIT_TIMEOUT_SECONDS:-60}"

echo "==> Starting docker compose services (db, redis)..."
docker compose up -d

echo "==> Waiting for Postgres to accept connections (timeout: ${WAIT_TIMEOUT_SECONDS}s)..."
elapsed=0
until docker compose exec -T db pg_isready -U "${POSTGRES_USER}" -h localhost >/dev/null 2>&1; do
    if [ "${elapsed}" -ge "${WAIT_TIMEOUT_SECONDS}" ]; then
        echo "Postgres did not become ready within ${WAIT_TIMEOUT_SECONDS}s." >&2
        echo "Check: docker compose logs db" >&2
        exit 1
    fi
    sleep 2
    elapsed=$((elapsed + 2))
done
echo "    Postgres is ready."

echo "==> Applying Alembic migrations (tolerant of empty chain)..."
# `alembic upgrade head` is a no-op when no migrations exist yet; treat an
# empty chain as success so fresh clones don't fail bootstrap.
if ! uv run alembic upgrade head; then
    echo "    alembic upgrade head failed — investigate before running flows." >&2
    exit 1
fi

cat <<'EOF'

==> Stack is up. Next commands:

    # Sanity-check DB connectivity
    uv run python __main__.py check-db

    # Ingest jobs from every source enabled in /settings
    uv run python __main__.py ingest --limit 30

    # Score ingested jobs
    uv run python __main__.py score --limit 30

    # Run the FastAPI bridge for the web dashboard
    uv run python __main__.py web

    # In another terminal, run the Next.js dashboard
    cd web && pnpm dev

EOF
