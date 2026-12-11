# syntax=docker/dockerfile:1
# Hireex Lite: one container with PostgreSQL 17 + pgvector, Redis, the API and
# the prebuilt static export.
#
# Build:  docker build -t hireex:candidate .
# Run:    docker run -d -p 127.0.0.1:8080:8080 -v hireex-lite-data:/data hireex:candidate
#
# The image is built from locked dependencies (`uv sync --frozen`,
# `pnpm install --frozen-lockfile`) and contains no `.env`, key, or user data.
# Startup performs no outbound request; all services bind 127.0.0.1.

ARG NODE_IMAGE=node:22-bookworm-slim
ARG PYTHON_IMAGE=python:3.12-slim-bookworm
ARG UV_VERSION=0.11.3
ARG HIREEX_BUILD_SHA=dev

FROM ${NODE_IMAGE} AS web
WORKDIR /web
ENV NEXT_TELEMETRY_DISABLED=1
RUN corepack enable && corepack prepare pnpm@12.23.0 --activate
# next-env.d.ts is gitignored; Next.js regenerates it during the build.
COPY web/package.json web/pnpm-lock.yaml web/pnpm-workspace.yaml \
     web/tsconfig.json web/next.config.ts \
     web/postcss.config.mjs web/eslint.config.mjs web/components.json web/i18n.ts ./
RUN pnpm install --frozen-lockfile
COPY web/app ./app
COPY web/components ./components
COPY web/lib ./lib
COPY web/messages ./messages
COPY web/public ./public
COPY web/scripts ./scripts
# Legal drafts are read from the repository root at build time.
COPY docs/legal /docs/legal
RUN pnpm build:static

FROM ${PYTHON_IMAGE} AS runtime
ARG HIREEX_BUILD_SHA=dev
ARG UV_VERSION=0.11.3
ARG DEBIAN_FRONTEND=noninteractive

RUN pip install --no-cache-dir "uv==${UV_VERSION}"

# PostgreSQL 17 and pgvector come from the official PGDG suite for bookworm;
# Redis is the Debian bookworm package. gosu drops the application process to
# the unprivileged runtime user after the embedded services start.
RUN set -eux; \
    printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d; \
    chmod 0755 /usr/sbin/policy-rc.d; \
    mkdir -p /etc/postgresql-common; \
    printf 'create_main_cluster = false\n' > /etc/postgresql-common/createcluster.conf; \
    attempt=0; \
    until apt-get -o Acquire::Retries=3 update; do \
        attempt=$((attempt + 1)); \
        [ "$attempt" -ge 5 ] && exit 1; \
        sleep 3; \
    done; \
    apt-get install -y --no-install-recommends \
        ca-certificates curl gnupg gosu util-linux; \
    install -d /usr/share/postgresql-common/pgdg; \
    curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
        -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc; \
    echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list; \
    attempt=0; \
    until apt-get -o Acquire::Retries=3 update; do \
        attempt=$((attempt + 1)); \
        [ "$attempt" -ge 5 ] && exit 1; \
        sleep 3; \
    done; \
    apt-get install -y --no-install-recommends \
        postgresql-17 postgresql-17-pgvector redis-server; \
    apt-get purge -y --auto-remove gnupg; \
    rm -rf /var/lib/apt/lists/* /var/lib/postgresql/17/main; \
    groupadd --gid 10001 hireex; \
    useradd --uid 10001 --gid 10001 --create-home --home-dir /home/hireex \
        --shell /usr/sbin/nologin hireex; \
    mkdir -p /data/hireex /data/pg /data/redis /data/secrets; \
    chown -R hireex:hireex /data/hireex; \
    chown -R postgres:postgres /data/pg; \
    chown -R redis:redis /data/redis

ENV UV_PROJECT_ENVIRONMENT=/app/.venv \
    HIREEX_BUILD_SHA=${HIREEX_BUILD_SHA:-dev} \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH=/app/.venv/bin:/usr/lib/postgresql/17/bin:/usr/local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    HIREEX_PORT=8080 \
    HIREEX_DATA_DIR=/data/hireex \
    HIREEX_ALLOWED_HOSTS=localhost,127.0.0.1

WORKDIR /app
# Every copy of the image carries the license, its required notices and the
# third-party notices (LICENSE section 12).
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app ./app
COPY domain ./domain
COPY mcp ./mcp
COPY migrations ./migrations
COPY alembic.ini ./
RUN uv sync --frozen --no-dev
COPY --from=web /web/out ./app/web-dist
COPY deploy/lite/entrypoint.sh /usr/local/bin/hireex-entrypoint
RUN chmod 0755 /usr/local/bin/hireex-entrypoint \
    && chown -R root:root /app \
    && chmod -R a+rX /app

VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=10s --timeout=5s --start-period=60s --retries=6 \
    CMD curl -fsS http://127.0.0.1:8080/api/healthz || exit 1

ENTRYPOINT ["/usr/local/bin/hireex-entrypoint"]
