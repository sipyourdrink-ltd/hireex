// MT-06 ships, MT-08 owns, MT-18 wires next-intl
//
// Inline, ignorable, non-blocking upsell card. Shared by MT-06's
// onboarding surface (parsed-review tooltips, post-finalize tile,
// scan-progress strip flash) and MT-08's three approved moments
// (cap-hit header strip, disabled Advanced inputs, scroll-end ghost
// row). The contract: `role="note"`, no `role="dialog"`, no focus
// trap, no overlay — just a sibling DOM node next to whatever
// triggered it.
//
// MT-18: copy now resolves through `useTranslations('app.anchors')`
// so the same component renders the operator-native Russian on
// `/ru/...`, the Rioplatense Spanish on `/es/...` and so on. The 12
// approved keys live in `web/messages/<lang>/app.json` under the
// `anchors` namespace; the local `UPSELL_COPY` constant is gone.

"use client";

import { useTranslations } from "next-intl";
import * as React from "react";

import { type Plan, usePlan } from "@/lib/plan";
import { type AnchorScenario } from "@/lib/upsell-copy";

export interface UpgradeAnchorProps {
  /** Which approved copy string to render. */
  scenario: AnchorScenario;
  /** Visual mode the host surface wants. Defaults to inline. */
  mode?: "tooltip" | "tile" | "strip-flash";
  /**
   * Plan to upgrade _to_. Used for the Stripe-bound "See plus / pro"
   * link target. MT-09 owns `/billing`; today the link routes there
   * either way.
   */
  suggestedPlan?: Plan;
  /**
   * Optional ICU placeholders for scenarios that template counts
   * (e.g. `pro_taster_remaining` uses `{used}` / `{total}`). The
   * caller supplies them directly so the anchor stays a leaf.
   */
  vars?: Record<string, string | number>;
  className?: string;
}

/**
 * Renders the approved copy for `scenario` if and only if the user is on
 * a plan below `suggestedPlan`. Returns `null` otherwise so the calling
 * surface does not need to gate the mount itself.
 *
 * Accessibility:
 *   - `role="note"` so screen readers announce once and move on.
 *   - No close button — anchors are dismissed by underlying state
 *     change (cap rolls, plan upgrades, scroll past).
 *
 * The component is intentionally string-free — every visible sentence
 * comes from the `app.anchors` namespace in the locale catalog.
 */
export function UpgradeAnchor({
  scenario,
  mode = "tooltip",
  suggestedPlan = "plus",
  vars,
  className,
}: UpgradeAnchorProps): React.ReactElement | null {
  const { plan } = usePlan();
  const t = useTranslations("app.anchors");
  const tCta = useTranslations("app.anchors_cta");

  if (planRank(plan) >= planRank(suggestedPlan)) return null;

  // ICU placeholders are merged with caller-supplied vars; the empty
  // object is safe for keys that don't template (next-intl ignores
  // unused params).
  const copy = t(scenario, (vars ?? {}) as Record<string, string | number>);

  // CTA target: MT-344 ships the public /pricing surface; that's the
  // single canonical compare-plans page now. The query string
  // (`?upgrade={plan}`) is preserved so /pricing can scroll the
  // matching card into view if it wants to consume the hint.
  return (
    <aside
      role="note"
      aria-label={tCta("upgrade_label", { plan: suggestedPlan })}
      data-testid="upgrade-anchor"
      data-scenario={scenario}
      data-mode={mode}
      className={joinClassNames("hx-anchor", `hx-anchor--${mode}`, className)}
    >
      <p className="hx-anchor__line">{copy}</p>
      <a
        className="hx-anchor__cta"
        href={`/pricing?upgrade=${suggestedPlan}`}
      >
        {tCta("see_plan", { plan: suggestedPlan })}
      </a>
    </aside>
  );
}

const PLAN_ORDER: readonly Plan[] = ["free", "plus", "pro"];

function planRank(p: Plan): number {
  return PLAN_ORDER.indexOf(p);
}

function joinClassNames(...parts: Array<string | undefined>): string {
  return parts.filter((p): p is string => Boolean(p)).join(" ");
}
