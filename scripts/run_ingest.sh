#!/usr/bin/env bash
# HireEx ingest — scrape jobs from LinkedIn / JobSpy into the DB.
#
# Run in a terminal: `./scripts/run_ingest.sh [--limit 30] [--source linkedin]`
# Streams logs to stdout. Ctrl+C to stop.
#
# Prereqs:
#   - Backend stack up (run_back.sh — at least Postgres container).
#   - HIREEX_INGESTION__LINKEDIN_USERNAME / PASSWORD in .env.
#   - First-time interactive login may prompt for Playwright Chromium:
#       uv run playwright install chromium

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

exec uv run python __main__.py ingest "$@"
