#!/usr/bin/env bash
# HireEx full stack — db + redis + api + web via docker compose.
#
# Usage: ./scripts/run_all.sh [extra docker compose args...]
#   ./scripts/run_all.sh -d          # detached
#   ./scripts/run_all.sh --no-build  # skip rebuild
#
# For hot-reload dev, use scripts/run_back.sh + scripts/run_front.sh against
# the host venv / node; this script is for the one-command containerized run.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

if [ ! -f .env ]; then
  echo "run_all.sh: .env not found at ${REPO_ROOT}/.env" >&2
  echo "            copy .env.example and fill in OPENROUTER_API_KEY + LinkedIn creds" >&2
  exit 1
fi

exec docker compose up --build "$@"
