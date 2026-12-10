# Hireex UI component contract

Issue [#45](https://github.com/sipyourdrink-ltd/hireex/issues/45) uses the existing shadcn/Radix stack. This manifest describes the source and its acceptance boundaries; a successful static export does not mean the native installation was deployed.

## Design source and semantic roles

Canonical source: `sipyourdrink-ltd/design@6fc2824ee2a0f10e662e13043b34c9e994757d0c`. The consumer index contains exactly the three locally pinned Hireex SVG records. Its local projection hash is distinct from the full canonical catalog hash; token CSS remains a separately pinned direct copy. The checked-in token file and Hireex SVGs are pinned in `web/design/design.lock.json`; `web/app/globals.css` maps these tokens onto shadcn surface, text, border, primary, danger and focus roles.

Palette viewers, assembled from canonical HEX values:
- [Light](https://coolors.co/ffffff-f5f7f9-1f242b-5e646b-a85b1e)
- [Dark](https://coolors.co/0d1117-151a20-e4e8ed-a5abb4-d9a441)

The deterministic palette and contrast tests cover the values they assert. Both palette viewers were opened and their five HEX swatches inspected on 10 December 2026. Application-state evidence is recorded separately against exact source revisions.

## ReUI source and license

The Jobs table uses the **free ReUI Radix Data Grid** with **TanStack Table 9.0.0**. `@reui` is a shadcn registry namespace, not an npm package. Its configured registry is `https://reui.io/r/{style}/{name}.json`.

Pinned upstream: [keenthemes/reui@34c839ca20c576c99b1eb16739509431f1e5e1aa](https://github.com/keenthemes/reui/tree/34c839ca20c576c99b1eb16739509431f1e5e1aa). Source hashes, registry response hash and adaptations are recorded in `web/components/reui/data-grid/provenance.json`. The original MIT notice is preserved next to those files. This notice covers the vendored ReUI source; it does not choose a license for the Hireex application.

The fetched `radix-nova/data-grid.json` registry response contained Base UI imports and an internal icon placeholder. The implementation therefore copies only the three official pinned Radix grid source files and the pinned Spinner, rewiring imports to the existing local Radix controls and Lucide icons. It uses the existing native overflow container instead of the incompatible scroll wrapper. No paid template, runtime CDN, analytics or provider call is added.

Local adaptations:
- Render-derived provider values comply with the installed React hooks lint rules; a render-time ref publication cache was removed. Optional measurement and selection effects remain.
- The table accepts a caption before its colgroup and a minimum-width style.
- Narrow row DOM hooks preserve the existing roving keyboard focus, guarded activation and stable job IDs.
- Body cells support semantic `th scope="row"`, including when the role column is hidden.
- Radix checkboxes retain the labelled 44px hit target and controlled indeterminate state.
- Dense padding, numerical alignment, selected-row styling and logical resize handles preserve the existing Jobs behaviour.
- No spreadsheet editing, pinning, drag-and-drop or second virtualisation package is enabled.

## Jobs state ownership

The API remains the owner of filtering, sorting, page boundaries and the all-matching selection token. The grid uses manual sorting, filtering and pagination. It receives the **loaded server page** and the server total; it must not locally re-sort or re-filter those rows. URL state and the existing pager remain outside TanStack.

The row model is rendered through actual ReUI DataGrid primitives. The existing bounded window limits mounted rows only, preserving access to all loaded rows and keyboard navigation across windows. Selection uses stable job IDs. An all-matching token is a separate server contract and is never fabricated from loaded IDs.

Regression coverage includes controlled server ordering and refreshed data with stable IDs, single checkbox activation with off-page selection, partial/select-all state, token promotion/reversal, bulk actions, URL preservation, column visibility, RTL resize direction, density, drawer focus/Escape and 10,000-row windowing.

## Saved-profile and recovery ownership

Today, global Match, the Jobs drawer and Score receipts (also embedded under Agent → Match) share `web/lib/profile-readiness.ts`. A saved positive version plus meaningful profile content is required; missing, empty, pending, malformed and unavailable reads do not permit scoring. Installation/onboarding flags are not evidence of a saved profile. Each action repeats the existing profile GET immediately before its score POST, after any job-ID discovery. Recovery never automatically submits a score. The receipts panel serializes rescoring and aborts on unmount so competing rows cannot authorize a stale dispatch.

Today and global Match retain failed posting IDs across an unavailable profile. The Jobs drawer owns one cancellable score request; close, navigation and unmount cancel it, and a cancelled response cannot replace a newer request. Every drawer-open session starts a fresh profile read. Read versions prevent older initial/retry responses from overwriting a later preflight result.

User-triggered recovery holds focus on a stable region while its action changes, then focuses the available local action. Initial background reads do not move focus. Moving to another control cancels that focus intent. The drawer uses this stable region before Score activation so Radix's modal focus trap does not receive a removed focused button. Jobs' optimistic close state is released when the URL update arrives, allowing the same posting to reopen.

## Screen coverage and exceptions

| Surface | Shared components and preserved behaviour | Acceptance boundary |
| --- | --- | --- |
| Shared foundation | Button, Input, Checkbox, Select, semantic theme adapter, canonical token/assets lock | Source, tests and synthetic browser receipts |
| Today | Shared action hierarchy, cards, committed-profile readiness, Add profile recovery and preserved failed-ID retry | Exact profile-recovery receipt and independent native zoom review required |
| Jobs | ReUI DataGrid, Radix checkbox/menu, manual URL-backed Tabs, shared inputs/actions, external state and bounded windowing | Exact candidate build/browser and independent review required |
| Onboarding upload/review | Button, Input, Textarea and styled links; existing explicit consent preserved | Synthetic upload/review evidence; connect surface coverage follows |
| Shell | Shared navigation/language/theme/pipeline controls, intrinsic header wrapping and saved-profile Match guard | Exact boundary and profile-recovery receipts; native zoom remains separate |
| Settings and connect | Search results use wrapping Buttons; shared source Checkboxes keep queued autosave, rollback and the unavailable-but-selected exception. Onboarding stages source changes without sending them immediately. | Source selection is distinct from explicit one-use consent. |
| Admin | Shared manual Tabs for monitoring, users, sessions, invitations, jobs/discovery and audit. Arrow/Home/End move focus without fetching another panel; Enter activates. | Monitoring and denied access remain upstream of all panels. |
| Agent, discovery, ingest, stats and score | Shared Tabs, cards, tables, load/error states and shortcuts. An overview shortcut focuses the destination tab. Score receipts recheck readiness, including in Agent. | Review remains a link. No new pipeline commands or scoring policy. |
| Jobs aliases | Jobs, triage, applications, history, applied, skipped, rejected and archived mount the shared workbench. Localized filter presets, ranges, chips, duplicates, summaries and tiers. | Clear-all removes company and source; sort, direction and view survive. |
| Data and privacy | One labelled recent-job combobox, listbox with active descendant, arrows, Enter, Escape and a manual-ID Checkbox. | Selection is not submission. Browser- and user-supplied data are not translated. |
| Notifications, account and operator | Shared cards, badges, actions and feedback. Notification title marks read; the independent external link stays separate. | Existing optimistic rollback and access gates remain authoritative. |
| Legal and not-found routes | Existing localized surrounding UI and route handling. | Legal text remains the authoritative English document. |

### Native controls retained deliberately

The active `web/components` inventory outside the primitive and optional vendor internals contains 15 direct JSX control sites in eight files (one button, five inputs, nine selects). Counts refer to source locations, not repeated rows.

| File in web/components | Native sites | Reason |
| --- | ---: | --- |
| admin.tsx | 3 selects | User/run status and invitation role keep stable values and page resets. |
| app-shell.tsx | 1 select | Native language picker retains keyboard and mobile locale navigation. |
| command-palette.tsx | 1 input | Focused combobox inside Dialog owns its listbox, active descendant and shortcuts. |
| experience-switch.tsx | 1 input | Grouped radios preserve mutually exclusive selection and card descriptions. |
| jobs-page.tsx | 2 selects | Advanced filters retain an empty “Any” value that deletes the corresponding URL parameter. |
| jobs-table.tsx | 1 button | Specialized resize handle owns pointer capture and logical keyboard increments. |
| local-ai-settings.tsx | 1 select | Model choice preserves custom sentinel, installed model information and disabled download state. |
| onboarding.tsx | 3 inputs, 2 selects | Grouped work modes, multiple files, synchronous one-use consent, salary period and provider selection with explicit consent reset. |

The date field uses the shared Input with the platform date picker. Native disclosures in Today failures and the score breakdown retain summary/toggle semantics. Progress is informational: onboarding may only advance after its existing save and consent rules. The grid's unused optional pin/expansion controls and the excluded legacy `web/src` tree are outside the active route inventory.

## Verification and release

Use the repository's existing typecheck, lint, Vitest and static export commands through the approved Termalin runtime. Synthetic browser fixtures block external requests and mutation routes unless a test explicitly supplies a harmless local stub. Never use a real CV or remote provider to produce UI evidence.

Receipts bind commands, source SHA/tree, source hashes, browser routes/viewports/locales/themes and screenshot hashes. Native 200% browser zoom is distinct from CSS zoom or device-scale emulation. Preserve failed attempts and report their resolved or remaining findings.

PR #46 remains the implementation branch for #45. Reviewed source, protected-main checks, native installation and deployment are separate facts. The established native operator handles the final runtime handoff; do not replace a live runtime merely because a static export passes.
