/* MT-08 — Free-tier scroll-end ghost row (surface 8.c).
 *
 * Per ticket §8.c: "At end of daily 20 ranked jobs, append one
 * sentinel row containing `<UpgradeAnchor scenario='scroll_end' />`.
 * Not a job, no Apply/Skip, scrolls off naturally."
 *
 * The component renders nothing for non-Free users — Plus / Pro
 * already pass the daily cap, so the ghost row is dead weight on
 * those tiers. MT-10's triage list slots this *as the last row*
 * (or the row after the last visible job, if its grid sentinel
 * lives outside the row map).
 *
 * Anchor copy keys live in MT-06's `upsell-copy.ts`; per ticket
 * rule 5 we do not inline strings.
 */
"use client";

import * as React from "react";

import { usePlan } from "@/lib/plan";
// TODO(post-MT-06-merge): MT-06 ships `UpgradeAnchor` at this path.
import { UpgradeAnchor } from "@/components/upsell/UpgradeAnchor";

export interface ScrollEndAnchorProps {
  /** Optional className applied to the wrapper. */
  className?: string;
}

/** Render the Free-only scroll-end ghost row. Returns ``null`` for
 *  Plus / Pro callers and while the plan probe is in flight (avoids
 *  flash-of-anchor on a Plus user mid-load). */
export function ScrollEndAnchor({
  className,
}: ScrollEndAnchorProps): React.ReactElement | null {
  const { plan, ready } = usePlan();
  if (!ready || plan !== "free") return null;
  return (
    <div
      data-row="scroll-end-anchor"
      role="presentation"
      className={className}
    >
      <UpgradeAnchor
        suggestedPlan="plus"
        scenario="scroll_end_free_to_plus"
      />
    </div>
  );
}

export default ScrollEndAnchor;
