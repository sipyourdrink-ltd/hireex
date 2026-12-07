# Hireex behavior and acceptance matrix

This is a behavior-only clean-room input. It records observable product needs and corrections, not source structure. Implementation agents must not open earlier repositories or source-analysis transcripts. `P` means required for parity, `F` means a required correction of a known broken or missing behavior, and `E` means explicit supporting evidence.

## Product-wide shell

| ID | Level | Required behavior | Acceptance |
|---|---|---|---|
| SH-01 | P | Stable desktop rail (expanded/collapsed), mobile off-canvas navigation, sticky header, brand, account and health indicators | State survives reload; active route uses `aria-current`; health does not report success before readiness |
| SH-02 | P | Mobile drawer closes on navigation, Escape, backdrop and close control | Focus is trapped/restored, body scroll locks, RTL docks correctly |
| SH-03 | P | Light/dark/system theme, restrained presets and reset | Both themes meet WCAG contrast; no flash or inversion-only dark theme |
| SH-04 | F | Exposed EN/RU/HE selector, locale cookie/prefix and first-byte Hebrew RTL | All visible strings, dates, numbers and plurals follow locale; no English leakage |
| SH-05 | P | Command palette with search, recent actions, grouped navigation/workflow/filter/process/utility commands | Ctrl/Cmd+K, keyboard selection, disabled-state explanation, actual selected rows affected |
| SH-06 | F | Shortcut map generated from actual navigation and current page | Ctrl/Cmd+B, `/`, `.`, `?`, `g` chords, Alt+number, row keys; no retired routes or input interception |
| SH-07 | P | Toast host, shortcut help, accessible dialogs/sheets/drawers/popovers/tabs/menus/tooltips | Named controls, focus management, 44 px mobile targets, reduced motion |
| SH-08 | F | Every surface designs loading, empty, sparse, dense, error, offline/stale, success, disabled and focus states | Browser evidence at slow/error/empty/large-data fixtures, not only happy-path screenshots |

## First run and personal workspace

| ID | Level | Required behavior | Acceptance |
|---|---|---|---|
| ON-01 | P | Skippable CV, sources and AI steps; upload/paste and manual paths | All-skip completes with usable, clearly marked sample data; reopening an initialized install does not force onboarding |
| ON-02 | P | Up to six files, 10 MiB each/total, supported PDF/DOCX/RTF/MD/TXT | Per-file errors; unsupported/empty/timeout/mismatch extraction offers paste recovery |
| ON-03 | F | Editable extraction review including role, location, work modes and compensation; no read-only salary stub | Reload restores a 24 h per-user draft; success/reset clears it; every visible edit persists |
| ON-04 | F | Live product, never a shutdown-only login dead end | Local owner enters without login; remote user gets real configured auth |
| HOME-01 | F | Today opens the actual decision queue, not a decorative autoplay visualizer | Jobs and next action visible without animation; initialized landing preserved |
| HIST-01 | P | History tabs for applied/skipped/rejected/archived and legacy deep links | Locked action slice survives filter edits; unknown tab falls back safely |
| ACC-01 | F | Account includes profile/resume, plan state if enabled, language/timezone, privacy and sign-out | No orphaned privacy/language components or invalid links |

## Jobs, triage, and applications

| ID | Level | Required behavior | Acceptance |
|---|---|---|---|
| JOB-01 | P | Card stream, compact list and full table share one query model; mobile explicit actions replace gesture-only UI | All presentations show the same records and support selection/actions |
| JOB-02 | P | Literal role/company search; source, work type, location, posted/collected dates, score range, status and archive filters | URL restores filters; wildcard characters remain literal; invalid enums/sorts return controlled 400 |
| JOB-03 | F | Minimum and maximum score affect both jobs and stats; list and stats universe is explained and consistent | 60–80 filter includes only that range; total semantics do not silently diverge |
| JOB-04 | P | Deterministic sort with adjusted/raw scores, stable tie-breaks, null handling and bounded pagination | Default and cleared sort are identical; page boundaries and live announcements work |
| JOB-05 | P | Sticky table, tri-state sort, resize/visibility/density persistence, shift-range and keyboard selection | Preferences survive reload and density change; `aria-sort` and row labels present |
| JOB-06 | P | Per-user open/saved/applied/interview/offer/rejected/skipped actions plus independent archive | Unscored jobs can be acted on; unknown id 404; bulk limit enforced; user isolation verified |
| JOB-07 | F | Bulk bar available regardless of pay tier and across presentations | Select three, shift-extend, apply one bulk request; selection clears appropriately |
| JOB-08 | F | Real all-matching selection represented by a server-side query token | With total greater than page size, action affects every matching row, not just visible ids |
| JOB-09 | F | Durable Undo restores the previous action including open/no-action and archive state | Reload cannot leave a local-only false Undo; expiry and concurrent-change behavior tested |
| JOB-10 | F | Original-site link and mark-applied are distinct honest actions | Opening a site does not fabricate status; explicit mark persists |
| JOB-11 | F | Per-user company block with Undo and correct authorization | Non-admin can block for themselves; another user unaffected; no misleading 403 |
| JOB-12 | P | Drawer with full description, score/criteria/evidence, tailoring hint, source link, status actions, similar/duplicate information | Prev/next and deep link work even when item is off current page; mobile bottom sheet and desktop side panel |
| JOB-13 | P | Saved, applied, interview, offer, rejected and skipped views with timestamps, reason and private note | Note/reason persists per user and is included in export |
| JOB-14 | F | New-since-last-visit, named saved filters and fit disagreement feedback | Real persisted state; feedback can influence later scoring without exposing private data |
| JOB-15 | P | Rescore one/selected jobs and pipeline scoring with real progress | Trigger from UI, provider state and result refresh verified; no dormant scoring button |
| JOB-16 | F | Accessible chips/listboxes, no nested interactive cards, complete translations and local date formats | Keyboard and screen-reader checks in all three locales |

## Discovery, sources, and agent data

| ID | Level | Required behavior | Acceptance |
|---|---|---|---|
| DIS-01 | P | One engine serves UI, MCP, schedules and refresh; one active run per user | Concurrent starts return same id; every surface reports the same state |
| DIS-02 | P | Queued/active/paused/completed/stopped/limit/failed states, durable actor and lease recovery | Stop/pause/resume work across processes; orphan recovery tested |
| DIS-03 | F | Actual time/network/token bounds and consumption | Each limit ends the run with the correct reason; pagination and retries count |
| DIS-04 | P | Attempt history with outcome filters/paging; ordered per-run events and a real Logs route | Direct Logs nav never 404; events retain severity and order after reload |
| DIS-05 | P | Live status/events with compatible polling fallback | Disconnect/reconnect is visible; no fabricated SSE success; hidden-tab polling pauses |
| DIS-06 | P | Schedule enable/cadence/trigger history | Due scheduled run executes in Lite as well as multi-user; disabled schedule never starts |
| DIS-07 | P | Greenhouse/Lever/Ashby/RemoteOK adapters, off by default, source flags, attribution and polite fetch | Startup makes no outbound request; enabled fixture ingestion works without credentials |
| DIS-08 | P | Robots and refusal semantics, per-source failure isolation | 401/403/429/disallow stops that source for run, others continue; no identity fallback |
| DIS-09 | P | Exact idempotent ingest, first/last seen, canonical dedup and optional semantic near-duplicate handling | Re-run has no duplicate records; canonical and copied-score links inspectable |
| DIS-10 | P | Companies/status/details/postings, signals, queries and probes with filtering/pagination/facets | No orphan endpoint or detail dead end; cursor paging has no duplicates |
| DIS-11 | P | Filtered CSV exports with bounded work | Export matches visible filters and schema; provider failure is explicit |
| PROC-01 | F | Ingest/score process pages and shell controls use the same state machine | Start/pause/resume/stop and one-shot/scheduled modes never invoke a retired endpoint |
| STAT-01 | P | Score distribution, tier mix, funnel, conversion, hour heatmap, axes and model-cost trends | Window selector updates real data; accessible text equivalents and empty states |

## Profile, models, and scoring

| ID | Level | Required behavior | Acceptance |
|---|---|---|---|
| PROF-01 | P | Typed and raw profile editing, import/export/diff, per-user atomic writes and backup | Invalid/oversized/symlink writes rejected; health/psychological traits absent |
| PROF-02 | P | Extraction limits/timeouts and commit; embedding refresh best-effort | Commit survives embedding failure; no CV text written into logs |
| LLM-01 | P | Local Ollama, own-key provider and none; model list/test; write-only keys | `none` performs no model call; key never appears in response/export/log |
| LLM-02 | P | Local URL validation, DNS/IP checks, redirect/proxy restrictions and operator-only remote base URL | Metadata/link-local/credential/query/fragment URLs rejected; cross-user override rejected |
| LLM-03 | F | Local/native chat uses explicit context window and measured usage | Correct endpoint/window in fake-server test; no hidden provider call |
| SCORE-01 | P | Robust structured score parse, clamped criteria, evidence/missing/bonus, reasoning and tailoring | Partial/malformed payloads have tested behavior; no person-level judgement |
| SCORE-02 | P | Documented deterministic unified score and freshness adjustment | Boundary/monotonic tests; missing scores never masquerade as zero-quality people |
| SCORE-03 | P | Rescore claims, stale-claim recovery, per-user cache and model receipts | Concurrent scoring cannot double-write; usage is actual and per tenant |
| STRUCT-01 | P | Eight grounded posting fields, per-user overrides, rerun semantics and no-model outcome | Every extracted value has verbatim evidence; user correction survives rerun |
| STRUCT-02 | P | Structuring uses only posting text and counts against run tokens | No profile leakage; limit marks remaining unprocessed without aborting siblings |

## Settings, notifications, privacy, and MCP

| ID | Level | Required behavior | Acceptance |
|---|---|---|---|
| SET-01 | P | Scoring/profile, Sources, AI, Automation and Preferences tabs with URL deep links | Every input saves/reverts independently; running-process config warning where needed |
| SET-02 | F | Settings search finds/filters actual controls and all preferences are linked in navigation | No search that only outlines an unchanged page; no hidden preference URL |
| SET-03 | P | Source grid, followed companies/keywords, model/provider forms, auto-pipeline and dedup thresholds | Invalid values rejected; settings survive restart; all sources initially off |
| SET-04 | F | Real reset-to-default with safe undo and functional danger zone | Cancel changes nothing; confirm performs and verifies the reset |
| NOT-01 | P | In-app list, unread badge, individual/all dismissal, SSE and polling fallback, mobile entry | New event updates badge; failed optimistic dismiss rolls back |
| NOT-02 | P | Opt-in independent topics, quiet hours/timezone, digest frequency, signed unsubscribe | Defaults send nothing; quiet hours and dedup tested; no unscored `good match` |
| PRIV-01 | P | Full export with redacted secrets, preferences, attempts/events, actions, alerts, model receipts and sessions | Export schema contains all owned sections and no key value |
| PRIV-02 | P | Typed-confirmation deletion of all user-owned files/records, leaving shared corpus | Wrong confirmation 400; correct deletion verified table by table |
| PRIV-03 | P | Batched retention and observable maintenance | Idempotent runs, per-policy windows, missing optional module tolerated |
| MCP-01 | P | Status/hardware/model recommendation/confirmed download/CV/sources/discovery tools | Loopback only; explicit download confirmation; same run id as UI |
| MCP-02 | P | CV setup only under approved local processing | Own-key/none mode refuses without sending content |

## Authentication, admin, and commercial integration

| ID | Level | Required behavior | Acceptance |
|---|---|---|---|
| AUTH-01 | P | Local owner upsert, Host allowlist and remote-without-login refusal | Concurrent first requests share owner; rebinding 400; invalid boot fails closed |
| AUTH-02 | P | Secure magic-link/OIDC-compatible sessions, revocation, CSRF and role checks | Missing/invalid/revoked token 401; secure cookie and tenant isolation tests |
| ADMIN-01 | P | Dashboard/KPIs and real monitoring of DB/Redis/workers/providers/maintenance/discovery | Background-tab polling pauses; last update/failure cause visible |
| ADMIN-02 | P | Users search/filter/page/detail, invite/deactivate/reactivate/delete/restore/purge and audited impersonation | Non-admin sees no admin chrome; filters reset page; every mutation authorized/audited |
| ADMIN-03 | P | Jobs browser, plans/pricing, webhooks, settings, docs and ops run catalogue | No placeholder panels; upstream unavailable is explicit; EN/RU/HE docs coverage |
| ADMIN-04 | P | Admin can inspect/stop any discovery run with audit; cannot silently alter user data | Actor and action recorded; per-user data isolation preserved |
| BILL-01 | P | Optional configured checkout, portal, plans, entitlements/wallet and signed webhook reconciliation | Fake-provider integration tests; invalid signature rejected; no real charge |
| BILL-02 | F | Honest pricing margins and plan/quarterly/referral behavior only when provider is configured | No invented 100% margin or checkout success; demo disables mutations |

## Packaging and final black-box evidence

| ID | Level | Required behavior | Acceptance |
|---|---|---|---|
| PKG-01 | P | One command prints local URL, migrations complete, all assets readable, health ready | Fresh volume boot, no secrets in image, no startup outbound request |
| PKG-02 | P | Settings and user data survive restart and upgrade; rollback instructions are real | Same-volume restart/upgrade and synthetic rollback receipts |
| PKG-03 | P | ARM64 and AMD64 product images on the exact accepted SHA | Real install/health/UI checks on both, not only synthetic witnesses |
| QA-01 | F | Keyboard-only, screen reader semantics, reduced motion, 320/375 px mobile, light/dark, EN/RU/HE | Playwright + axe; main-screen Lighthouse accessibility at least 95 |
| QA-02 | P | Clean first-party provenance and complete tests | Zero unexplained earlier-source matches; standard suites pass; independent final review |
| DEP-01 | P | `hireex.ai` authenticated/local-product surface and `demo.hireex.ai` isolated seeded demo | Off-box HTTP/browser/API checks, TLS, tenant boundaries and disabled demo secrets/mutations |

## Final route inventory

The implementation must include functioning equivalents of Today, onboarding, History and its legacy status links, Account, Settings/Preferences, Settings (scoring/profile, sources, AI, automation), Ingest, Score, Stats, Agent/Discovery (overview, controls, runs, companies, signals, queries, probes, logs), Pricing and legal pages when enabled, Admin (dashboard, KPIs, users/detail, jobs, invitations, plans, pricing, webhooks, settings, docs, monitoring, ops, discovery), login/auth callbacks, privacy/data controls, install/operator check, and MCP setup.

A route listed here is not accepted merely because it renders. Its workflow, API state, authorization, accessibility, loading/error/empty states and localization must all have evidence.
