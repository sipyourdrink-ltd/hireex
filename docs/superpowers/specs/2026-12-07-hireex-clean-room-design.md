# Hireex clean-room product design

Status: implementation design, 7 December 2026. The owner explicitly directed a complete rewrite with no code from the January–July 2026 implementation, while retaining the full product functionality and a UI/UX at least as capable as the earlier product. This document is the only product input that implementation agents need. They must not open earlier repositories, screenshots, source-derived agent transcripts, or historical implementation bundles.

## Intent and outcome

Hireex is a self-hosted job-search workspace. It ingests public job postings chosen by the user, ranks them against an editable profile, supports fast triage and application tracking, explains background discovery, and gives the owner control of their data. It serves one local user without an account and supports authenticated multi-user and administration deployments with explicit configuration.

The result is a new, history-free repository with a canonical `main` checkout. The current candidate is a diagnostic reference only: it contains byte-identical earlier source and will not be published. A healthy container, a route returning HTTP 200, sample cards, or a test count is not product acceptance.

## Decisions already made by the owner

- Reimplement the entire product, not a Jobs-only MVP and not a cosmetic reskin.
- No earlier product source, tests, migrations, or edited copies in the new repository.
- Preserve or improve the full interaction model: dense tables, job drawers, filters, command palette, sidebar, responsive layouts, shadcn-style primitives, settings, administration, localization, and working workflows.
- Use the canonical checkout, not persistent Git worktrees.
- Use DeepSeek thinking subagents for implementation and independent reviews; do not substitute another provider silently.
- Publish only after functional acceptance. The desired public surfaces are `hireex.ai` and `demo.hireex.ai`.

## Approaches considered

### A. Continue patching the current candidate

Rejected. It has a smaller surface than the earlier product and contains 263 byte-identical earlier files, including core modules and tests. More patches would not establish either functional parity or clean provenance.

### B. Jobs-only clean-room MVP

Rejected. It would provide a useful demo sooner but would silently reduce the requested product to a small subset and leave the existing backend and interaction gaps unresolved.

### C. Full behavior-first clean-room implementation (chosen)

Source-analysis agents describe behavior, state machines, and contracts. Fresh implementation agents receive only this behavior specification and newly written code. They choose new structure and implementations, using pinned upstream libraries. Core local product ships first as a vertically usable increment; multi-user, administration, billing-provider integration, packaging, and deployment follow in gated increments. An increment is never represented as completion of the full request.

The owner handed the implementation approach to the engineering session and asked it to proceed without another design-selection round. Library choices, module names, schemas, and file layout below are engineering decisions, not claims that the owner selected them.

## Goals

1. Full local product behavior, including first-run setup, source selection, profile extraction/editing, ingestion, scoring, triage, applications, discovery, notifications, privacy, local model support, operator tools, and MCP setup.
2. Full interaction parity or better on desktop and mobile, with all controls connected to real state and explicit empty/loading/error/offline states.
3. Authenticated multi-user and administration behavior, including invitations, user administration, monitoring, plans/pricing, webhooks, and optional billing-provider operations when configured.
4. One-command local installation with persistent data, safe upgrades, and no outbound request at startup.
5. EN/RU/HE throughout, including first-paint RTL, pluralization, localized dates/numbers, and an exposed language selector.
6. A traceable clean-room record, independent spec and quality reviews, and black-box browser/API acceptance for every functional slice.

## Non-goals and anti-goals

- No shutdown notice, retired SaaS tombstone, fake login, fake checkout, invented provider success, or demo data presented as real.
- No copied source with renamed identifiers, reformatted syntax, or hash-changing cosmetic obfuscation.
- No automatic model calls, purchases, job-board scraping, email sending, billing charge, account mutation, DNS change, or production deployment during tests.
- No second discovery lifecycle, client-only Undo presented as durable, inert budgets, enabled controls that always fail, or hardcoded usage counters.
- No collection of health, psychological, or personality traits from a CV or profile.
- No requirement to reproduce known defects or unreachable screens. Missing functionality is exposed coherently; broken behavior is corrected.
- No forced migration of the owner's private historical data into a public demo.

## Repository and dependency boundaries

The new root contains newly authored `app/` (API and application services), `domain/` (pure behavior and validation), `web/`, `migrations/`, `mcp/`, `deploy/`, `scripts/`, `tests/`, and `docs/`. It does not contain a historical export or Git history.

Backend: Python 3.12, FastAPI, Pydantic, SQLAlchemy async, Alembic, PostgreSQL 17 with pgvector, Redis, and HTTPX. Frontend: Next.js 16 App Router static export, React 19, TypeScript, Tailwind 4, and shadcn/ui generated from the pinned upstream CLI. Interaction libraries are pinned in the new lockfile: Radix primitives used by shadcn, TanStack Table/Virtual, React Hook Form, Zod, cmdk, Sonner, vaul, lucide, and Recharts where an accessible chart cannot be expressed cleanly with native SVG. Testing uses pytest, Vitest, Testing Library, Playwright, and axe-core. Exact compatible versions are resolved and locked as an explicit implementation task; no dependency is assumed merely because it is common.

No new code is copied from an earlier repository. Upstream-generated shadcn and third-party assets retain their licenses and pinned upstream provenance. If a byte comparison matches an earlier third-party file, it must be justified by the identical upstream artifact; first-party matches are release blockers. Whitespace edits to disguise a match are prohibited.

## Runtime architecture

### One application, explicit deployment modes

- **Lite:** loopback-bound single user, one HTTP port, embedded PostgreSQL/pgvector and Redis, persistent `/data`, no login. The Host allowlist refuses DNS rebinding. Remote exposure combined with passwordless mode refuses to boot.
- **Authenticated:** external PostgreSQL/Redis, secure sessions, real magic-link/OIDC-compatible authentication, CSRF protection for cookie mutations, per-user authorization, row-level security, and role checks. Secrets are supplied at runtime and never baked into an image.
- **Demo:** isolated seeded tenant with synthetic records clearly marked as sample. Provider keys, real CVs, email delivery, checkout, account administration, and destructive operations are unavailable. Demo data is reset by a separate controlled operation, never by a visitor.

The API and static frontend share one port in Lite. Health checks distinguish liveness from readiness and do not report readiness before migrations and static assets are usable.

### One discovery engine

A single discovery service owns manual and scheduled runs, MCP starts, triage refresh, counters, events, schedules, stop/pause/resume, and admin inspection. There is no parallel legacy ingest state machine.

Run states are `queued`, `active`, `paused`, `completed`, `stopped_by_user`, `limit_reached`, and `failed`. A lease and heartbeat recover orphaned work. One in-flight run per user is enforced transactionally; repeated start returns the existing run. Stop and pause are durable cross-process requests with actor and timestamps. Resume continues within the same recorded limits. Every network request and model token is measured, not compared with a decorative constant. Source failure is isolated and explained while other sources continue.

Public source adapters cover Greenhouse, Lever, Ashby, and RemoteOK. All are off by default. Requests identify Hireex honestly, respect robots and source terms, and treat 401/403/429 or a robots refusal as terminal for that source during the run. No alternate identity, key, or user agent is used to continue a refused request. Ingest is idempotent, attributes the original URL, and preserves first/last seen timestamps. Exact and semantic duplicate handling is explicit and reviewable.

### Scoring and profile

The user can paste a CV or upload supported documents, inspect extraction, correct every resulting profile field, and skip setup. Only extracted text needed for the selected operation goes to the explicitly selected model. Psychological and health traits are discarded. Profile writes are validated, size-bounded, atomic, backed up, and scoped to the user.

Scoring works with an operator-selected local Ollama model or a user's own provider key. `none` means no model call and a visible explanation. The local-model client validates URLs, blocks metadata/link-local destinations and redirects, and does not use ambient proxy settings. In multi-user mode only the operator can choose a local base URL. Keys are write-only and redacted from exports and logs.

A score explains fit, not the worth of a person. Persisted criteria, evidence, missing requirements, reasoning, and tailoring suggestions support the score. A documented deterministic formula combines model criteria and freshness; tests cover boundaries, monotonicity, and missing scores. Scoring can be triggered per item, per selection, and by the pipeline. Without a model, all non-AI workflows still function.

### Jobs, triage, and applications

A single query contract serves Today, History, Applications, and admin Jobs. It supports literal text search, source/work-mode/company/location/date/score filters, action and archive states, stable multi-column-compatible deterministic sorting, and bounded pagination. `max_score` affects both list and stats. Stats clearly describe their universe and agree with list semantics. Until real scoring lands in Task 32, default ranking is `recent` with deterministic tie-breaks; Task 32 changes the default to adjusted fit so unscored rows never degrade into an arbitrary id-only ranking.

Actions are open, saved for later, applied, interview, offer, rejected, and skipped; archive is independent. Every action is per user. Bulk actions work on visible selections and on a real server-side all-matching query token, never on a local promise that affects only the current page. Selection and bulk actions are not paywalled.

Undo restores the actual previous server state, including open/no-action, within a recorded expiration window. The API returns prior and resulting states and invalidates affected per-user caches. External application-site navigation does not silently change status; a separate explicit action marks applied. Company blocking is per user, has an undo path, and is not an admin-only action disguised as a consumer control.

Applications is a first-class view over per-user action history. Status, timestamps, private note, and reason are visible and editable. The earlier product did not provide interview scheduling, attachments, or reminders; those are not claimed as parity features. New since-last-visit markers, saved filter views, and fit-disagreement feedback are included because they are required by the approved first-run/product needs, not because an earlier component happened to exist.

### Discovery and agent surfaces

Overview, Controls, Runs, Companies, Signals, Queries, Probes, and Logs are real routes. Overview shows current state, last completion, actual budget use, source progress, and recent activity. Controls implement start/stop/pause/resume and bounded hunts. Runs supports outcome filters and paging. Every run has ordered severity-labelled events, with polling as a compatible fallback and SSE where supported. Cursor pagination prevents duplicate items. CSV exports respect filters and server limits. Companies exposes its details and postings rather than leaving orphaned API endpoints.

### Notifications

In-app notifications are opt-in by topic, newest first, paginated, and dismissible individually or together. SSE updates the badge, with polling fallback and mobile access. Preferences support independent good-posting, discovery-issue, and tracked-closed topics, quiet hours and timezone. Only genuinely scored matches are described as good matches. Email is sent only with operator-configured delivery, respects frequency and quiet hours, and uses signed one-click unsubscribe links.

### Settings, profile, and privacy

Scoring/profile, Sources, AI providers, Automation, Preferences, Account, and Data & Privacy are reachable from navigation. Settings search filters or navigates to actual controls rather than merely highlighting cards. Every editor has validation, save/revert, success/error feedback, and a stale-process explanation where relevant.

Data export includes all user-owned sections with secrets redacted. Deletion requires explicit confirmation, removes user-owned records and files, and leaves only the shared public job corpus. Fit feedback and workspace preferences are included. Retention and maintenance jobs are observable, idempotent, and tested. No privacy link points to a missing route.

### Administration and optional commercial module

Admin includes dashboard/KPIs, users and user detail, jobs browser, invitations, plans, pricing, webhooks, settings, docs, monitoring, ops, discovery inspection, and audit. Authorization is enforced on the server and admin chrome never flashes for unauthorized users. Monitoring explains the latest failure in plain language, polls only while visible, and exposes actual service health.

Billing is a separately activated provider integration, not a mock checkout. It supports checkout, portal, plans, wallet/entitlement reconciliation, signed webhooks, retries, and clear upstream-unavailable states. Tests use a fake provider at the HTTP boundary; no real charge is made. Demo mode disables commercial mutations. Multi-user administration includes invitations, deactivate/reactivate, soft-delete/restore/purge policy, impersonation with audit, and row-level tenant isolation.

### MCP setup

The local MCP server provides status, hardware check, model recommendation, explicitly confirmed model download, CV setup, source listing/selection, and discovery start through the same discovery engine as the UI. It is loopback-only, uses no arbitrary URL fetch, and refuses CV upload when the selected mode would send it to an unapproved provider.

## UI/UX system

The interface is a calm, dense workbench, not a marketing visualizer or a chat window. The stable frame has a collapsible desktop rail, accessible mobile drawer, sticky header, notification access, language/theme controls, user menu, and route-aware status. One primary action dominates each section. There is no autoplay, gamification, shaming counter, gratuitous gradient/glow, or idle animation.

The signature move is an inspectable fit-and-provenance drawer: score criteria, matched evidence, source/original link, and run history are connected in one review surface. Its competence proof is real recorded evidence and live pipeline state, not a decorative metric.

Light and dark themes are independently contrast-tested. One restrained accent, logical spacing, tabular numbers, restrained radii/shadows, and lucide icons form the visual system. Motion is 100–200 ms and removed under reduced motion. Comfortable and compact density are persisted with filters, columns, sidebar state, scroll position, and open item where appropriate.

Jobs supports card, compact, and full data-table presentations; mobile supplies explicit actions rather than gesture-only controls. Tables include sort semantics, resize, visibility, shift-range selection, sticky headers, and keyboard navigation. Drawers are side panels on desktop and bottom sheets on mobile. Dialogs, alert dialogs, popovers, tabs, dropdowns, tooltips, toasts, command menu, forms, and skeletons use consistent shadcn-based behavior.

Keyboard support includes command palette, sidebar toggle, help, route navigation, row navigation, drawer navigation, and item actions. Shortcuts never fire while editing text and cannot drift from the actual navigation map. All icon buttons have names; sort headers expose `aria-sort`; checkbox groups have legends; modal focus is trapped/restored; touch targets are at least 44 px; no nested interactive elements are used.

Every visible string is in EN/RU/HE catalogs. Hebrew is RTL from the first response byte and logical CSS properties mirror layout. Date, relative-time, number, and plural formatting follow the active locale. Broken English-only areas in the earlier product are not reproduced.

## State and failure design

Each surface defines empty, first-run, sparse, dense, loading, refreshing, error, offline/stale, success, disabled, focus, and hover states. Loading preserves layout. Errors say what happened and the next safe action. Polling pauses in hidden tabs and resumes with freshness indication. Optimistic mutations roll back visibly. No empty-state sample card is indistinguishable from real data.

A disabled integration explains its missing configuration. A failed external dependency does not erase local work. Queue and provider failures are not converted to success. Unknown execution outcomes are reconciled before retry.

## Implementation sequence and ownership

1. Repository bootstrap, behavior contracts, schema baseline, test harness, clean-room scanner.
2. Boot, Lite identity, persistence, settings, first-run, application shell, i18n.
3. Jobs persistence/list/triage/applications and complete Jobs UI.
4. Discovery, sources, event streams, schedules, and complete Discovery UI.
5. Profile, local models, scoring, posting structuring, and AI settings.
6. Notifications, privacy, retention, operator, MCP.
7. Authenticated multi-user, admin, optional billing integration.
8. Docker/installer, upgrade/rollback, offline and no-outbound checks.
9. Browser parity, accessibility, localization, responsive and visual acceptance.
10. Clean-room audit, full test matrix, independent final review, ARM64/AMD64 builds, release, edge deployment.

Implementation agents receive only this design, the accompanying behavior matrix, current new repository files, and their exclusive writable paths. Parallel tasks never share a writable file or a Git index. Git mutations are serialized by the coordinator. Every task receives a fresh implementer, then an independent spec reviewer, then an independent quality reviewer. Failed review returns to the implementer with the findings. No review is replaced by the implementer's self-report.

## Acceptance and release gates

- Every route and workflow in the behavior matrix has API and browser evidence, including error and mobile states.
- Standard backend, frontend, typecheck, lint, migration, Docker, installer, upgrade, and rollback commands pass on the exact candidate tree.
- Playwright covers primary workflows at desktop and 320/375 px mobile widths, keyboard-only operation, EN/RU/HE, dark/light themes, reduced motion, and axe checks. Main-screen Lighthouse accessibility target is at least 95.
- Clean-room comparison reports no identical first-party source files; third-party matches have pinned upstream evidence. New Git history contains only clean-room commits.
- No secrets, personal profile data, employer identifiers, local absolute paths, private chat text, or historical repository metadata enter public artifacts.
- A fresh local image starts with no keys, makes no startup outbound request, serves every static asset as the runtime user, persists settings, and restores its data after restart and upgrade.
- Demo proves seeded behavior without exposing mutation/provider surfaces. Authenticated deployment proves tenant isolation and admin access controls.
- ARM64 and AMD64 images and install receipts refer to the exact accepted public SHA. D319/D322-style synthetic packaging witnesses are supporting evidence only, not substitutes for product acceptance.
- Release creation, DNS/production changes, and public communications use their existing explicit owner authorization. Off-box checks verify `hireex.ai` and `demo.hireex.ai`, not only a container on the build host.

The project is not done while any claimed surface is a placeholder, any required workflow remains unverified, the candidate still contains earlier first-party code, or public deployment is only asserted rather than observed.

## Builder-check resolutions

### Public access and authentication

`hireex.ai` is an invite-only authenticated deployment of the accepted product, not an open-registration abuse surface and not a retired-service landing page. Magic-link authentication is the primary flow and requires explicitly configured SMTP; there is no fake development login in production. A local single-user installation remains passwordless and loopback-only. `demo.hireex.ai` is a separate deployment of the same accepted image with an isolated synthetic tenant and disabled external side effects, not a shared production tenant. Invitations, mail health, and abuse controls are operator features.

### Commercial behavior and configuration

LemonSqueezy is the billing adapter. `none` is the default and returns an honest billing-disabled result; a separate fake HTTP provider is used in tests. Plan slugs are `free`, `plus`, and `pro`. Historical fixture values are Plus $9/month with $5 monthly model credit and Pro $29/month with $25 credit; rollover is capped at three times the monthly grant. These are test fixtures, not authorization to publish prices. Actual prices, sale availability, tax/presentment, store/product/variant IDs, quarterly variants, and referral activation are operator/owner configuration. Lite is not a paid product.

Credit is spent before wallet balance. Top-ups are fixed $5/$10/$25/$50 tokens with idempotent external-order handling. Failed model calls refund their debit. A paid model's quote and receipt are recorded in USD cents. Quarterly and referral programs remain inactive unless explicitly configured. Referral reward payout is a manual operator action; no nonexistent automatic reward path is claimed.

### Discovery graph definitions

A **Signal** is an append-only observation that may indicate hiring: channel, source URL/text, entity mentions, strength, observed/consumed timestamps, run and metadata. Deterministic company resolution happens first; a model classification is optional and can never promote on an ambiguous/error result. Signals are read-only to users and link to their source and resolved company.

A **Query** is an intended search/expansion with text (at most 500 characters), intent (`seed`, `expansion_probe`, or `recovery`), channel, fired time, new-posting yield, and cost decay. Boot/seed planning actually inserts consistent query records before firing them; no free-form intent violates the enum. Only configured web-search channels can fire, using the user's own search key. Yield, priority, filters, cursor pagination, and CSV are real.

A **Probe** is a cached model answer keyed by kind and input hash, with JSON output, model, token cost, duration, run and timestamp. Kinds are `classify_signal`, `relevance_gate`, and `boot_decomposition`. Entries expire after 30 days. A deterministic fallback is not cached as a successful model answer. No provider is called without an explicit model configuration.

A **bounded hunt** is a session of the same unified discovery engine, not a separate agent implementation. It has per-tick defaults of 120 seconds, 5,000 tokens, and 500 HTTP requests and session defaults of 3,600 seconds, 50,000 tokens, and 5,000 requests, all configurable within documented bounds. It uses global and per-domain rate limits, at most 20 search calls per tick, duplicate similarity floor 0.97, priority floors, and cooperative stop/pause/resume. Diminishing returns are evaluated over three consecutive ticks. The standard Lite attempt defaults remain 300 seconds, 100 requests, and 50,000 tokens unless the operator changes them. All counters are measured and every limit identifies its actual effect.

Signals, Queries, Probes, and Hunts share the Discovery attempt/run history and controls. No legacy RQ/agent state machine is recreated merely to reproduce old names.

### Company and board catalog

There is no fabricated universal company directory and no provider-board enumeration. Greenhouse/Lever/Ashby slugs come from a validated per-user/operator list and an optional explicitly imported seed dataset. The shipped list is empty. Users can add, edit, and remove slugs; model-assisted slug drafting is optional and never performs network discovery by itself. Followed companies are named preferences used, with keywords, to compose searches; the UI does not imply that following guarantees a feed, filter, or notification. Demo companies and postings are synthetic.

### Legacy URLs

`/applied`, `/skipped`, and `/rejected` lock the corresponding action while including archived rows. `/archived` selects the independent archive flag. `/history?status=applied|skipped|rejected|archived` maps to the same views. `/triage` is the open decision queue. `/applications` presents `next`, `applied`, `interview`, `offer`, `rejected`, and `skipped`; there are no `/next`, `/interview`, or `/offer` aliases. Localized English paths remain prefix-free, with `/ru/...` and `/he/...` equivalents.

The eight grounded posting fields are `role_title`, `company_title`, `role_location`, `work_type`, `salary_min`, `salary_max`, `salary_currency`, and `keywords_extracted`. Work type is remote/hybrid/onsite or absent, currency is an uppercase three-letter code, salary values are positive, and user corrections always win.

### Localization approval

All catalogs receive an independent non-author RU review and an independent HE review, plus automated completeness, plural, direction, and browser checks. No native-human linguistic approval is claimed unless a human actually performs it. Machine-assisted translation is acceptable as a draft only until those independent reviews pass. Documentation inside Admin uses the same locale catalogs; no EN/RU-only toggle remains.

### Canonical repository transition and comparison corpus

The canonical new repository is `/Users/sasha/code/products/hireex-oss` on a fresh `main`. Before new source is written, the entire earlier candidate is moved without deletion to `/Users/sasha/code/products/_archive/hireex-oss-pre-cleanroom-20261207`; its complete refs are also preserved in `/Users/sasha/code/products/_archive/hireex-oss-pre-cleanroom-20261207.bundle`. The registered release worktree is moved intact to the archive and pruned from the old repository's worktree registry, leaving only the canonical checkout. The current diagnostic Docker volume stays untouched and the already-built container keeps running.

Only the newly authored design, parity matrix, and plan are copied into the new root. No earlier source, test, migration, lockfile, asset, or Git metadata is copied. Implementation agents are restricted to the new root. The coordinator alone runs the provenance scanner against the archived candidate and `/Volumes/Stuff/code/products/hireex`, which remain outside implementation-agent scope. There is no force-push, direct publication of a private historical repository, or reuse of a tainted remote.

The current diagnostic volume is not a production data source. Historical database migrations are not carried over and no automatic migration from the old schema is promised. Upgrade/rollback acceptance applies to the new repository's releases; any historical import is a separate, explicit, data-level migration rather than source or schema copying.

### Release infrastructure and packaging evidence

Local builds use `hireex:candidate`. The public registry path is decided only with the accepted public repository; historical `ghcr.io/chernistry/hireex-api` and `ghcr.io/hireex/web` names do not authorize overwriting an existing image or exposing a private repository. GitHub Actions on Ubuntu 24.04, QEMU, and Buildx are the existing available multi-architecture build mechanism. The new release must produce and push a real ARM64/AMD64 manifest only after acceptance; the older workflow built but did not publish one.

The deployment target is the existing owned VPS discovered through the ops inventory, with Caddy/Cloudflare TLS as supported by the current estate. Actual host, exposure path, registry, and DNS records require a fresh read-only preflight and an exact dry-run plan before any mutation. `hireex.ai` is the invite-only application; `demo.hireex.ai` is the separate synthetic demo. Public release namespace, billing configuration, external provider keys, mail delivery, and production data are never inferred from old configuration.

D319 is retained as historical evidence about synthetic packaging review, not a product feature or permission to ship an unverified UI. D322 has no established definition in the reachable evidence and is not used as a gate. The rewrite gets new product-image, installer, browser, API, and architecture receipts on its own accepted SHA; no earlier witness is carried forward as acceptance of different code.
