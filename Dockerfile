# HireEx — one image: the API with in-process discovery, plus an embedded
# PostgreSQL (with pgvector) and Redis for lite mode.
#
#   docker build -t hireex .
#   docker run -d --name hireex -p 127.0.0.1:8080:8080 \
#     --add-host=host.docker.internal:host-gateway -v hireex-data:/data hireex
#
# Lite mode (no HIREEX_DATABASE__URL): the entrypoint starts PostgreSQL and
# Redis inside the container on 127.0.0.1, keeps all state in /data, runs the
# migrations and serves the API for one local user. With HIREEX_DATABASE__URL
# (and REDIS_URL) set, the same image runs against external services instead.
# See docs/lite-mode.md.
#
# Nothing in this image carries a key, a default secret or a telemetry
# endpoint. Model-provider and search keys are entered by the user in
# settings; the database password is generated on first start and kept in
# the data volume.

# ---------------------------------------------------------------------------
# Reserved stage: web UI build.
#
# web/ builds offline after the package install (checked: the build step
# below with --network=none succeeds). It stays disabled: next.config sets
# output "standalone" (a Node server, not a static export), and several page
# paths (/sources, /profile, /status, /notifications) are also API routes on
# the same origin. Serving it needs a decision on how the UI reaches the API
# (prefix or proxy) and Node in the runtime image. The API serves
# /app/web-dist at "/" when it contains an index.html (api/routes/setup.py).
#
#   FROM node:22-bookworm AS web
#   WORKDIR /web
#   COPY web/package.json web/pnpm-lock.yaml web/pnpm-workspace.yaml ./
#   RUN corepack enable && pnpm install --frozen-lockfile
#   COPY web/ ./
#   RUN --network=none pnpm build
# ---------------------------------------------------------------------------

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

# Reserved: copy the web UI build once the "web" stage above exists.
# COPY --from=web /web/out /app/web-dist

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
