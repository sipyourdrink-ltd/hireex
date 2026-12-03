# HireEx — one image: the API with in-process discovery and the static web
# UI on one port, plus an embedded PostgreSQL (with pgvector) and Redis for
# lite mode.
#
#   docker build -t hireex .
#   docker run -d --name hireex -p 127.0.0.1:8080:8080 \
#     --add-host=host.docker.internal:host-gateway -v hireex-data:/data hireex
#
# Lite mode (no HIREEX_DATABASE__URL): the entrypoint starts PostgreSQL and
# Redis inside the container on 127.0.0.1, keeps all state in /data, runs the
# migrations and serves, for one local user, the web UI at "/" and the API
# under "/api". With HIREEX_DATABASE__URL (and REDIS_URL) set, the same image
# runs against external services instead, with the API routes at the root.
# See docs/lite-mode.md.
#
# Nothing in this image carries a key, a default secret or a telemetry
# endpoint. Model-provider and search keys are entered by the user in
# settings; the database password is generated on first start and kept in
# the data volume.

# ---------------------------------------------------------------------------
# Web UI: a static export served by the same process as the API.
#
# The web app builds as a static export when NEXT_OUTPUT=export is set at
# build time; the output (web/out) is copied to /app/web-dist. In lite mode
# the one process serves it at "/" and the API under "/api" (api/single.py),
# so the image needs no Node at run time. NEXT_PUBLIC_API_BASE=/api tells the
# web client, at build time, that the API lives under "/api" on the same
# origin.
#
#   docker build -t hireex .                      # with the web UI (default)
#   docker build --build-arg WITH_WEB=0 -t hireex .   # API only, no Node stage
#
# With WITH_WEB=1 the build fails with a clear message when the web build
# does not produce web/out/index.html (for example while the web app has no
# static-export switch yet); WITH_WEB=0 skips the web stage entirely and "/"
# answers a JSON pointer to /api/setup/status. The web build runs with no
# network after the package install and with Next.js telemetry off.
# ---------------------------------------------------------------------------
ARG WITH_WEB=1

FROM node:22-bookworm AS web-1
ENV NEXT_TELEMETRY_DISABLED=1 \
    COREPACK_ENABLE_DOWNLOAD_PROMPT=0
WORKDIR /web
COPY web/package.json web/pnpm-lock.yaml web/pnpm-workspace.yaml ./
RUN corepack enable && pnpm install --frozen-lockfile
COPY web/ ./
RUN --network=none NEXT_OUTPUT=export NEXT_PUBLIC_API_BASE=/api pnpm build \
 && if [ ! -f out/index.html ]; then \
        echo "The web build did not produce web/out/index.html. The web app must build as a static export when NEXT_OUTPUT=export is set. Build with --build-arg WITH_WEB=0 for an image without the web UI." >&2; \
        exit 1; \
    fi \
 && mv out /web-dist

# WITH_WEB=0: an empty directory, from the runtime base image (no extra pull).
FROM python:3.12-slim-trixie AS web-0
RUN mkdir /web-dist

FROM web-${WITH_WEB} AS web

FROM python:3.12-slim-trixie AS runtime

LABEL org.opencontainers.image.title="HireEx"

# PostgreSQL 17 + pgvector and Redis from the Debian archive; tini reaps
# processes and forwards signals.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        postgresql-17 \
        postgresql-17-pgvector \
        redis-server \
        tini \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --create-home --home-dir /home/hireex --shell /usr/sbin/nologin hireex

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_NO_CACHE=1

RUN pip install --no-cache-dir uv==0.11.3

WORKDIR /app

# Dependencies first (cache-friendly): lockfile + pyproject only.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY . .
RUN uv sync --frozen --no-dev \
 && cp -n config/candidate_profile.example.toml config/candidate_profile.toml \
 && cp -n config/search_queries.example.toml    config/search_queries.toml \
 && cp -n prompts/score_job.example.md          prompts/score_job.md \
 && cp -n prompts/filter_job.example.md         prompts/filter_job.md \
 && chmod 0755 deploy/lite/entrypoint.sh

# Build-time guard: fail if a local environment file reached the image.
RUN set -eu; \
    if find /app -path /app/.venv -prune -o -type f \( -name '.env' -o -name '.env.local' \) -print | grep -q .; then \
        echo "Local environment file found in image context, aborting build." >&2; \
        exit 1; \
    fi

# The web export (empty with WITH_WEB=0). Static files only: served by the
# API process, read-only for the app user.
COPY --from=web /web-dist/ /app/web-dist/

# Pre-release terms and third-party licence notices travel with the image.
COPY PRIVATE-PRERELEASE.txt THIRD_PARTY_NOTICES.md /app/

# Defaults that make `docker run` work with no env editing. The local model
# server is the host's Ollama (needs --add-host=host.docker.internal:host-gateway
# or the extra_hosts entry in compose.lite.yml).
ENV PATH=/app/.venv/bin:$PATH \
    HIREEX_PORT=8080 \
    HIREEX_DATA_DIR=/data \
    HIREEX_LOCAL_LLM_BASE_URL=http://host.docker.internal:11434

VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=5 \
  CMD python -c "import os,sys,urllib.request; p=os.environ.get('HIREEX_PORT','8080'); sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{p}/healthz', timeout=3).status == 200 else 1)"

ENTRYPOINT ["tini", "--", "/app/deploy/lite/entrypoint.sh"]
