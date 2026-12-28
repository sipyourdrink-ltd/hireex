FROM node:22-alpine@sha256:2dcba0c1231f6aeb65339ab6c76a46f4c1e5f697de5a48243abdcbf50edbc498 AS node

FROM node AS base
ENV PNPM_HOME="/pnpm"
ENV PATH="$PNPM_HOME:$PATH"
RUN corepack enable

FROM base AS deps
WORKDIR /app/web
COPY web/package.json web/pnpm-lock.yaml web/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile

FROM base AS builder
WORKDIR /app/web
ENV NEXT_TELEMETRY_DISABLED=1
ENV NEXT_OUTPUT=standalone
# Empty default lets deployments proxy the API at the same origin (/api or Caddy)
# rather than baking http://localhost:8000 into a VPS image.
ARG NEXT_PUBLIC_API_BASE=""
ENV NEXT_PUBLIC_API_BASE=$NEXT_PUBLIC_API_BASE
COPY --from=deps /app/web/node_modules ./node_modules
COPY web/ .
COPY docs/legal /app/docs/legal
RUN pnpm run build

FROM node AS runner
WORKDIR /app
ENV NODE_ENV=production
ENV HOSTNAME=0.0.0.0
ENV PORT=3000
RUN addgroup --system --gid 1001 nodejs \
  && adduser --system --uid 1001 nextjs
COPY --from=builder --chown=nextjs:nodejs /app/web/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /app/web/.next/static ./.next/static
COPY --from=builder --chown=nextjs:nodejs /app/web/public ./public
# Every copy carries the license and the required notices (LICENSE section 12).
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
ARG HIREEX_BUILD_SHA=dev
ARG HIREEX_VERSION=dev
LABEL org.opencontainers.image.source="https://github.com/sipyourdrink-ltd/hireex" \
      org.opencontainers.image.licenses="LicenseRef-Hireex-JSL-1.0" \
      org.opencontainers.image.version="${HIREEX_VERSION}" \
      org.opencontainers.image.revision="${HIREEX_BUILD_SHA}"
USER nextjs
RUN test -s server.js
EXPOSE 3000
CMD ["node", "server.js"]
