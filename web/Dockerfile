# HireEx web dashboard — Next.js 16 on Node 20.
#
# NEXT_PUBLIC_API_BASE must be baked in at build time because Next.js inlines
# any NEXT_PUBLIC_* var into the client bundle during `pnpm build`. The
# browser runs on the host, not inside the container, so the URL has to be
# reachable from the host — hence http://localhost:8000, which maps to the
# host-published port of the `api` service.

FROM node:20-slim

# wget is needed by the compose healthcheck; node:20-slim ships with
# neither wget nor curl. Without it, healthcheck CMD-SHELL exits 127
# every interval, container reports "unhealthy", and `docker compose
# up --wait` fails the deploy. Install via apt to keep the image
# layer small.
RUN apt-get update \
 && apt-get install -y --no-install-recommends wget \
 && rm -rf /var/lib/apt/lists/*

# pnpm via corepack (no global install needed).
RUN corepack enable

WORKDIR /app/web

# Install deps first for layer caching.
COPY web/package.json web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile

# Build-time API base — inlined into the client bundle.
# Default targets dev (compose maps the API at host port 8000). Production
# builds override this with --build-arg (e.g. https://api.example.com) so
# the prod web bundle hits the public origin, NOT localhost.
ARG NEXT_PUBLIC_API_BASE=http://localhost:8000
ENV NEXT_PUBLIC_API_BASE=${NEXT_PUBLIC_API_BASE}

# Operator-facing public settings, all optional and empty by default:
#   NEXT_PUBLIC_SITE_URL       public origin used by robots.txt / sitemap
#   NEXT_PUBLIC_ALLOW_INDEXING "true" lets crawlers index the site
#   NEXT_PUBLIC_SUPPORT_EMAIL  contact address shown in the UI; hidden when empty
ARG NEXT_PUBLIC_SITE_URL=
ENV NEXT_PUBLIC_SITE_URL=${NEXT_PUBLIC_SITE_URL}
ARG NEXT_PUBLIC_ALLOW_INDEXING=
ENV NEXT_PUBLIC_ALLOW_INDEXING=${NEXT_PUBLIC_ALLOW_INDEXING}
ARG NEXT_PUBLIC_SUPPORT_EMAIL=
ENV NEXT_PUBLIC_SUPPORT_EMAIL=${NEXT_PUBLIC_SUPPORT_EMAIL}

# MT-661: ``NEXT_PUBLIC_APP_ORIGIN`` is the canonical browser-facing
# origin (e.g. ``https://app.example.com``). Used by the auth-callback
# proxy to validate that an upstream-emitted absolute Location URL
# really points at the same deploy before stripping it back to a path.
# Default falls through to ``NEXT_PUBLIC_SITE_URL`` (the apex landing
# host) only when this var is unset, which is fine for dev.
ARG NEXT_PUBLIC_APP_ORIGIN=
ENV NEXT_PUBLIC_APP_ORIGIN=${NEXT_PUBLIC_APP_ORIGIN}

# NEXT_PUBLIC_ENV controls the env badge in the UI (prod → no badge).
ARG NEXT_PUBLIC_ENV=dev
ENV NEXT_PUBLIC_ENV=${NEXT_PUBLIC_ENV}

# Cloudflare Turnstile public sitekey. Production override comes from the
# GitHub Actions docker.yml build-args block. Empty default forces the
# magic-link form into a degraded "Sign-in unavailable" state in prod
# instead of falling back to the always-passes test sitekey, which would
# render a "For testing only" banner to real visitors.
ARG NEXT_PUBLIC_TURNSTILE_SITE_KEY=
ENV NEXT_PUBLIC_TURNSTILE_SITE_KEY=${NEXT_PUBLIC_TURNSTILE_SITE_KEY}

# Bring in the rest of the web source and build.
COPY web/ ./
RUN pnpm build

ENV NODE_ENV=production \
    HOSTNAME=0.0.0.0 \
    PORT=3000

# Drop root before the runtime stage. ``node`` (uid 1000) ships in the
# upstream node:20-slim image; chown /app so pnpm + Next.js can still
# write their runtime caches (.next/cache, etc.). Caddy in front handles
# privileged ports; the container only listens on 3000.
RUN chown -R node:node /app
USER node

EXPOSE 3000

CMD ["pnpm", "start"]
