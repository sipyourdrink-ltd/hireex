/* MT-344 — typed mirror of core/billing/plans.py::DEFAULT_PLANS.
 *
 * The /pricing page renders three plan cards from this constant. Values
 * match the Python source byte-for-byte so the public comparison page
 * cannot drift from what the backend bills. If DEFAULT_PLANS changes,
 * update this file in the same commit.
 *
 * `Free / Plus / Pro` here use slugs identical to core/billing/plans.py
 * (`free`, `plus`, `pro`) — they are the strings stored in `users.plan`
 * and consumed by the `/api/billing/checkout` endpoint as
 * `plan_or_topup`.
 */

import type { Plan } from "@/lib/plan";

/** One plan tier as rendered on /pricing. */
export interface PlanTierInfo {
  /** Wire slug — must match `users.plan`. */
  slug: Plan;
  /** Display label (locale-overridden via `app.pricing.tiers.{slug}.name`). */
  name: string;
  /** Monthly price in USD cents. */
  price_cents: number;
  /** Plain-English tagline shown under the price. */
  tagline_key: string;
  /** Feature bullet keys consumed via `t(`tiers.${slug}.features.${k}`)`. */
  feature_keys: readonly string[];
  /** Marks the recommended plan with the "Most popular" eyebrow. */
  highlighted: boolean;
}

/** Mirrors core/billing/plans.py::DEFAULT_PLANS (price_cents column).
 *  Other fields (queries_max, runs_per_day, …) are surfaced via the
 *  feature bullets below — the comparison page is a marketing surface,
 *  not a reflection of the full PlanEntry schema. */
export const PLAN_TIERS: readonly PlanTierInfo[] = [
  {
    slug: "free",
    name: "Free",
    price_cents: 0,
    tagline_key: "tiers.free.tagline",
    feature_keys: [
      "ranked_jobs",
      "scoring_runs",
      "history",
      "model_quick",
    ] as const,
    highlighted: false,
  },
  {
    slug: "plus",
    name: "Plus",
    price_cents: 900,
    tagline_key: "tiers.plus.tagline",
    feature_keys: [
      "ranked_jobs",
      "scoring_runs",
      "ai_credit",
      "history",
      "model_sharper",
      "queries",
    ] as const,
    highlighted: true,
  },
  {
    slug: "pro",
    name: "Pro",
    price_cents: 2900,
    tagline_key: "tiers.pro.tagline",
    feature_keys: [
      "ranked_jobs",
      "scoring_runs",
      "ai_credit",
      "history",
      "model_all",
      "queries_unlimited",
      "agents",
    ] as const,
    highlighted: false,
  },
] as const;

/** $1.99/mo addon, sold next to Plus/Pro on /pricing. */
export const NERD_PACK_ADDON = {
  slug: "nerd_pack" as const,
  name: "Nerd Pack",
  price_cents: 199,
} as const;

/** Format USD-cents as a `$X` or `$X.YY` string for marketing copy. */
export function formatPrice(cents: number): string {
  if (cents === 0) return "$0";
  if (cents % 100 === 0) return `$${cents / 100}`;
  return `$${(cents / 100).toFixed(2)}`;
}
