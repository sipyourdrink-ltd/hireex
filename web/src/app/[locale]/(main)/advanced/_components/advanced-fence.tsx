/* MT-10 — Advanced page fence.
 *
 * The MT-08 `<DisabledIfBelow>` wrapper takes a single editable child;
 * Advanced pages are whole subtrees with many inputs, so we use
 * `<fieldset disabled>` — the spec's native cascade — to lock every
 * descendant form control in one stroke. An `<UpgradeAnchor>` is mounted
 * once per page (not once per control) so a Free user looking at
 * `/advanced/scoring` sees a single inline upsell at the top of the
 * subtree, never twelve.
 *
 * View-all / edit-Pro: when the caller's plan is at or above ``min`` the
 * fence renders children as-is (no fieldset, no anchor) so the cost is
 * limited to one usePlan() read.
 */
"use client";

import * as React from "react";

import { UpgradeAnchor } from "@/components/upsell/UpgradeAnchor";
import { type AnchorScenario } from "@/lib/upsell-copy";
import { type Plan, usePlan } from "@/lib/plan";
import { cn } from "@/lib/utils";

export interface AdvancedFenceProps {
  /** Minimum plan that can edit this page's controls. */
  min: Plan;
  /** Anchor copy key to surface above the fence. */
  scenario?: AnchorScenario;
  /** Optional className applied to the fieldset (or the unblocked
   *  fragment's wrapping `div` — falls back to nothing when unblocked). */
  className?: string;
  children: React.ReactNode;
}

/** Wrap an Advanced subtree in a `<fieldset disabled>` when the caller
 *  is below ``min``, with a single inline UpgradeAnchor mounted as a
 *  sibling above the fieldset. Above the threshold this is a passthrough.
 */
export function AdvancedFence({
  min,
  scenario,
  className,
  children,
}: AdvancedFenceProps): React.ReactElement {
  const { plan, hasFeature, ready } = usePlan();
  // While the proxy is in flight render disabled to avoid flashing
  // enabled-then-disabled controls under a free fixture.
  const blocked = !ready || !hasFeature(min);
  if (!blocked) return <>{children}</>;

  // Choose a sensible default scenario for the two anchor moments this
  // surface uses. Free → plus for queries/sources; plus → pro for
  // scoring weights — the explicit `scenario` prop overrides.
  const fallback: AnchorScenario =
    plan === "free"
      ? "disabled_field_free_to_plus"
      : "disabled_field_plus_to_pro_weights";

  return (
    <div data-advanced-fence={min} data-current-plan={plan}>
      <UpgradeAnchor
        suggestedPlan={min}
        scenario={scenario ?? fallback}
        mode="strip-flash"
        className="mb-3"
      />
      {/* `disabled` on a fieldset cascades to every native form
          descendant per the HTML spec — input, select, textarea, button.
          Custom widgets that read their own state (sliders built on
          divs) won't observe it; those must consume `<DisabledIfBelow>`
          directly inside their own page body. */}
      <fieldset
        disabled
        aria-disabled
        className={cn("contents", className)}
      >
        {children}
      </fieldset>
    </div>
  );
}

export default AdvancedFence;
