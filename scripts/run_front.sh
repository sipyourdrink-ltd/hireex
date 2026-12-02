#!/usr/bin/env bash
# HireEx frontend — one command.
#
# Idempotent: copies .env.local from example if missing, installs deps,
# starts `pnpm dev` on http://localhost:3000.
# Open in a terminal: `./scripts/run_front.sh`
# Stop with Ctrl+C.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
WEB_DIR="$(cd -- "${SCRIPT_DIR}/../web" && pwd)"
cd "${WEB_DIR}"

if ! command -v pnpm >/dev/null 2>&1; then
  echo "==> pnpm not found — bootstrapping via corepack"
  corepack enable
  corepack prepare pnpm@latest --activate
fi

if [ ! -f .env.local ]; then
  echo "==> [1/3] .env.local missing — copying .env.local.example"
  cp .env.local.example .env.local
else
  echo "==> [1/3] .env.local OK"
fi

echo "==> [2/3] pnpm install (prefer-offline)"
pnpm install --prefer-offline

echo "==> [3/3] pnpm dev on http://localhost:3000"
echo ""
exec pnpm dev
