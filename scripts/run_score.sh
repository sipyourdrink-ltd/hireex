#!/usr/bin/env bash
# HireEx score — score unscored jobs via OpenRouter and persist.
#
# Run in a terminal: `./scripts/run_score.sh [--batch-size 20] [--concurrent 5]`
# Streams logs. Ctrl+C to stop.
#
# Prereqs:
#   - Backend stack up (run_back.sh — Postgres).
#   - OPENROUTER_API_KEY set in .env (default + fallback models too).

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

exec uv run python __main__.py score "$@"
