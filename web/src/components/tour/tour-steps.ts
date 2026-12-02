/* MT-874 — tour step registry (MVP placeholders).
 *
 * Three placeholder steps point at the three top-level user surfaces
 * we expect new HireEx users to discover in order:
 *
 *   1. Score   — the freshly-uploaded resume + role-fit pill.
 *   2. Account — wallet balance + plan-tier pill.
 *   3. Settings — model picker + auto-pipeline toggle.
 *
 * Real targets ship with later PRs that own each surface; MVP just
 * needs the engine + the registry shape so a follow-up can extend
 * ``TOUR_STEPS`` without churning the shell.
 */

import type { TourStep } from "./tour-types";

export const TOUR_STEPS: TourStep[] = [
  {
    id: "score-overview",
    pageId: "score",
    page: "/",
    selector: "[data-tour='score-card']",
    title: "Your role fit at a glance",
    description:
      "This card shows how well your latest resume matches the role HireEx scored most recently. Tap a row to drill into the breakdown.",
    side: "bottom",
    align: "center",
  },
  {
    id: "account-wallet",
    pageId: "account",
    page: "/account",
    selector: "[data-tour='wallet-pill']",
    title: "Account & wallet",
    description:
      "Your plan tier and remaining credit live here. Top up in two clicks; downgrades take effect at the next cycle.",
    side: "bottom",
    align: "end",
  },
  {
    id: "settings-models",
    pageId: "settings",
    page: "/settings",
    selector: "[data-tour='settings-models']",
    title: "Tune the engine",
    description:
      "Pick the model HireEx scores against, toggle auto-refresh, and import or export your settings. Hidden behind the Nerd Pack on free.",
    side: "bottom",
    align: "start",
  },
];
