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

ARG NODE_IMAGE=node:22-bookworm-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070
ARG PYTHON_IMAGE=python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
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

FROM ${PYTHON_IMAGE} AS python-app
ARG HIREEX_BUILD_SHA=dev
ARG UV_VERSION=0.11.3
ARG DEBIAN_FRONTEND=noninteractive

# Update these PyPI wheel hashes with UV_VERSION (Bookworm amd64, arm64).
RUN printf '%s %s %s\n' \
        "uv==${UV_VERSION}" \
        '--hash=sha256:0fde893b5ab9f6997fe357138e794bac09d144328052519fbbe2e6f72145e457' \
        '--hash=sha256:45006bcd9e8718248a23ab81448a5beb46a72a9dd508e3212d6f3b8c63aeb88a' \
        > /tmp/uv-requirements.txt \
    && pip install --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/uv-requirements.txt \
    && rm /tmp/uv-requirements.txt

# Refresh inherited Bookworm packages and fail if the configured repositories
# cannot provide the reviewed security fixes.
RUN set -eux; \
    printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d; \
    chmod 0755 /usr/sbin/policy-rc.d; \
    attempt=0; \
    until apt-get -o Acquire::Retries=3 update; do \
        attempt=$((attempt + 1)); \
        [ "$attempt" -ge 5 ] && exit 1; \
        sleep 3; \
    done; \
    apt-get install -y --no-install-recommends --only-upgrade \
        libpam-modules libpam-modules-bin libpam-runtime libpam0g \
        libzstd1 login passwd zlib1g; \
    for requirement in \
        libpam-modules=1.5.2-6+deb12u3 \
        libpam-modules-bin=1.5.2-6+deb12u3 \
        libpam-runtime=1.5.2-6+deb12u3 \
        libpam0g=1.5.2-6+deb12u3 \
        libzstd1=1.5.4+dfsg2-5+deb12u1 \
        login=1:4.13.1+dfsg1-0+deb12u1 \
        passwd=1:4.13.1+dfsg1-0+deb12u1 \
        zlib1g=1:1.2.13.dfsg-1+deb12u1; do \
        package="${requirement%%=*}"; \
        minimum="${requirement#*=}"; \
        installed="$(dpkg-query -W -f='${Version}' "$package")"; \
        dpkg --compare-versions "$installed" ge "$minimum"; \
    done; \
    apt-get install -y --no-install-recommends ca-certificates curl; \
    rm -rf /var/lib/apt/lists/*

ENV UV_PROJECT_ENVIRONMENT=/app/.venv \
    HIREEX_BUILD_SHA=${HIREEX_BUILD_SHA:-dev} \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH=/app/.venv/bin:/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin

WORKDIR /app
# Every copy carries the license and the required notices (LICENSE section 12).
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app ./app
COPY domain ./domain
COPY mcp ./mcp
COPY migrations ./migrations
COPY alembic.ini ./
RUN uv sync --frozen --no-dev
# Inherited by the api and runtime stages.
ARG HIREEX_VERSION=dev
LABEL org.opencontainers.image.source="https://github.com/sipyourdrink-ltd/hireex" \
      org.opencontainers.image.licenses="LicenseRef-Hireex-JSL-1.0" \
      org.opencontainers.image.version="${HIREEX_VERSION}" \
      org.opencontainers.image.revision="${HIREEX_BUILD_SHA}"

# API and worker for Compose deployments with separate PostgreSQL and Redis.
# A Compose command can replace the default API command with the worker.
FROM python-app AS api
COPY api ./api
COPY core ./core
COPY flows ./flows
COPY utils ./utils
COPY config/*.example.toml config/settings.toml config/job_filter.toml ./config/
COPY prompts/*.md ./prompts/
COPY prompts/archetypes ./prompts/archetypes
COPY prompts/system ./prompts/system
COPY prompts/user/overrides.md.example ./prompts/user/overrides.md.example
EXPOSE 8000
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]

# Default Lite image with embedded services and a bundled static export.
FROM python-app AS runtime
# PostgreSQL 17 and pgvector come from the official PGDG suite for bookworm;
# Redis is the Debian bookworm package. gosu drops the application process to
# the unprivileged runtime user after the embedded services start.
RUN set -eux; \
    mkdir -p /etc/postgresql-common; \
    printf 'create_main_cluster = false\n' > /etc/postgresql-common/createcluster.conf; \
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
        gnupg gosu util-linux postgresql-17 postgresql-17-pgvector redis-server; \
    apt-get purge -y --auto-remove gnupg; \
    rm -rf /var/lib/apt/lists/* /var/lib/postgresql/17/main; \
    groupadd --gid 10001 hireex; \
    useradd --uid 10001 --gid 10001 --create-home --home-dir /home/hireex \
        --shell /usr/sbin/nologin hireex; \
    mkdir -p /data/hireex /data/pg /data/redis /data/secrets; \
    chown -R hireex:hireex /data/hireex; \
    chown -R postgres:postgres /data/pg; \
    chown -R redis:redis /data/redis

ENV PATH=/app/.venv/bin:/usr/lib/postgresql/17/bin:/usr/local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    HIREEX_PORT=8080 \
    HIREEX_DATA_DIR=/data/hireex \
    HIREEX_ALLOWED_HOSTS=localhost,127.0.0.1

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
