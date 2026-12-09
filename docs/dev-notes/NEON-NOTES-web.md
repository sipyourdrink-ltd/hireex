# NEON-NOTES: Web Interface (Part B)

Branch: `neon/web`

## Tooling & Pinned Dependencies

- Framework: Next.js `16.5.0` (App Router), React `19.3.1`, TypeScript `5.9.3`, Tailwind CSS `4.3.5`.
- Component library: upstream `shadcn/ui` installed via `shadcn` CLI version **`4.23.1`** (`web/components.json`, 11 generated components under `web/src/components/ui/`).
- Exact dependency pinning: every version in `web/package.json` is pinned with no `^` or `~`, and `web/pnpm-lock.yaml` is committed.
- Third-party licences: `THIRD_PARTY_NOTICES.md` lists `lucide-react` (`1.86.0`, ISC) and every other direct runtime and dev UI dependency.

## Local-Model Integration Point (UI Rules §4)

- Dedicated client module: `web/src/lib/local-model-client.ts`
- Default base URL: `http://localhost:11434` (`DEFAULT_LOCAL_MODEL_BASE_URL`)
- Typed functions: `normalizeLocalModelBaseUrl`, `getLocalModelStatus`, `listLocalModels`, `testLocalModelConnection`, `getLlmSettings`, `saveLlmSettings`, `saveLocalModelConfig`
- Wired backend contract:
  - `GET /api/local-models/status` (no body -> `{ mode, available, base_url, model, reachable, message }`)
  - `POST /api/local-models/test` (`{ base_url, model }` -> `{ ok, message, models }`; handles 422 `invalid_base_url` and 403 impersonation)
  - `GET /settings/llm` & `PUT /settings/llm` (`{ mode, local: { base_url, model }, own_key: { key_set } }`; write-only key)
- When offline or unmounted, every client function falls back cleanly to a calm no-AI state without throwing unhandled errors.
- Shared UI component (`web/src/components/local-model-panel.tsx`) is mounted on both Onboarding (`/welcome`, Step 3) and Sources & AI (`/sources`).

## How Each Section of `ui-rules-20261202.md` Is Met, Screen by Screen

### Global Shell (`web/src/components/app-shell.tsx`, `web/src/app/globals.css`, `web/src/lib/workspace-context.tsx`)

- **§1 Premium & calm**: One deep-teal accent (`#0f5c6e` light / `#5cb8cc` dark), independently tuned charcoal dark theme (`#101418` background, `#171c22` cards, `#bcc8d6` muted foreground), single Inter/system sans type family with <= 3 sizes per screen, 4/8 px spacing scale, `lucide-react` icons only (no emoji), focus rings (`:focus-visible`), skeleton loaders, motion <= 180 ms disabled under `prefers-reduced-motion`.
- **§2 AuDHD-friendly**: Predictable sidebar + header layout with one primary action slot on every screen, skip-to-main-content link, short plain sentences, paging (never infinite scroll), no autoplay/timers, Undo bar (`role="status"`) instead of confirmation dialogs, persisted filters/open item/theme/density, comfortable/compact density toggle.
- **§3 Psychologically safe**: Neutral «fit» terminology with plain reasons, «Closed» label for rejected applications with zero red alarm styling, no shaming counters/streaks/badges, global «Hide fit» toggle, Disagree feedback action, visible privacy notices where data is entered, calm non-blaming error messages.
- **§4 Local model**: Full base URL (`http://localhost:11434`), model picker, and «Test connection» UI backed by `web/src/lib/local-model-client.ts`.
- **§5 Sources & outside services**: Source name + original URL exposed wherever postings appear; Remote OK links carry NO `nofollow`; TechCrunch links to the full article with unchanged item text; «Apply on original site» always opens the original URL; Tavily disclosure + explicit opt-in checkbox before entering a key; every keyed service is off with a plain message when no key is entered.
- **§6 Notices**: `THIRD_PARTY_NOTICES.md` generated from `web/package.json` and installed package metadata, including `lucide-react` (ISC).

### Screen-by-Screen Coverage

| Screen | Route | Spec items | UI rules highlights |
|---|---|---|---|
| Postings | `/` | Items 4, 5, 6, 9 | Best-fit-first sorting, text search, filters (work mode, source, status, min fit, date), new-since-last-visit indicator, strict paging, Remote OK (no `nofollow`), TechCrunch (unchanged text + article link), collapsed-by-default fit criteria, Disagree feedback, bulk status/notes with Undo, remembered filters & open item, sample-data banner with invented companies only. |
| Setup / Onboarding | `/welcome` | Item 1 | 3 visible steps (1/3 CV upload/paste, 2/3 boards & companies, 3/3 local model or own key); every step skippable leaving sample data usable; visible privacy reassurance. |
| Profile | `/profile` | Item 2 | Inspect/edit backend `CandidateProfile` fields (`candidateProfile`, `core`/`secondary` skills, `constraints`, `hard_no`, `preferences`); asks/stores nothing about health, personality, or psychology; privacy reassurance banner. |
| Sources & AI | `/sources` | Item 3 | Toggle public job boards, manage companies & keywords, set discovery cadence, full Local Model panel, OpenRouter own-key input (off when empty), Tavily disclosure + explicit opt-in checkbox + own-key input. |
| Applications | `/applications` | Item 6 | Grouped by status tabs (`Shortlisted`, `Applied`, `Interviewing`, `Offer`, `Closed`, `Skipped`); neutral `Closed` presentation; inline status change with Undo and private notes. |
| Discovery | `/discovery` | Item 7 (Part A 1-7) | At-a-glance status card, single primary Start/Stop button, collapsible schedule & bounds (time, network, tokens), newest-first paged attempt history with outcome filter, counts & limit usage, time-ordered event log. |
| Data & Privacy | `/data` | Item 8 | One-click JSON export (never includes API keys), Delete everything with immediate Undo, outside-services transparency table showing only enabled/configured services. |
| Install Check | `/status` | Item 10 | Confirms Hireex web UI is running, checks `/healthz`, lists clear 3-step next actions. |
| Operator Console | `/operator` | Items 11, 12 (Part A 8) | One-sentence discovery health with timestamp & `docker compose logs api-worker` hint, multi-user invite/remove table with tenant-isolation statement, read-only cross-user discovery attempts with Stop control. |

## Stubs Replaced

- `docker-compose.yml`, `compose.public.yml`, `deploy/vps/compose.yaml`: re-enabled `web` service + added `web/Dockerfile`
- `Makefile`: re-enabled `front` target
- `.github/workflows/ci.yml`: added `web` job (lint, typecheck, unit tests; no new workflow triggers)

## Verification Results

- TypeScript (`pnpm run typecheck`): 0 errors
- ESLint (`pnpm run lint`): 0 errors, 0 warnings
- Next.js build (`pnpm run build`): 11/11 static pages compiled cleanly
- Vitest (`pnpm test`): **16 passed** (`tests/unit/local-model-client.test.ts`: 5, `tests/unit/web-spec-items.test.tsx`: 11 covering Items 1–12 & UI rules)
- Playwright + `@axe-core/playwright` (`pnpm run test:e2e`): **9 passed / 9** across all 9 routes in BOTH light and dark themes with **0 WCAG 2.0/2.1 A/AA violations** (100% axe pass rate across all main screens, well above the ≥ 95 target).
