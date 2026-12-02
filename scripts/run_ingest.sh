#!/usr/bin/env bash
# HireEx ingest — pull jobs from the enabled official sources (ATS
# board APIs, Remote OK, We Work Remotely) into the DB.
#
# Run in a terminal: `./scripts/run_ingest.sh [--limit 30] [--source greenhouse]`
# Streams logs to stdout. Ctrl+C to stop.
#
# Prereqs:
#   - Backend stack up (run_back.sh — at least Postgres container).
#   - Optional: HIREEX_HTTP__CONTACT in .env to add a contact to the
#     outbound User-Agent.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

exec uv run python __main__.py ingest "$@"
