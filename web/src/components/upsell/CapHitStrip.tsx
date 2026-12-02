/* MT-08 + MT-305 — Cap-hit header strip.
 *
 * Renders an inline ``<UpgradeAnchor scenario="cap_hit">`` above the
 * triage list (or any list-shaped surface) when the caller's
 * remaining cap on a tracked metric drops to zero. The strip is
 * non-blocking: in-flight rescores still finish; a Free user with
 * cap_hit==0 sees the anchor *and* the next-day reset implied by
 * the copy (per MT-06's `upsell-copy.ts` registry).
 *
 * Per ticket §8.a / acceptance §"No anchor surface uses
 * `role='dialog'`": the anchor is a `role="note"`. The strip itself
 * is a `<div data-strip="cap-hit">` so MT-10 can target it from CSS
 * without re-implementing the contract.
 *
 * MT-305: the strip leads with a *gain-frame* "tomorrow at HH:MM"
 * promise so the user is paid in anticipation rather than punished
 * for hitting today's cap. The upgrade anchor sits below the promise
 * as a secondary line.
 *
 * MT-109: emits ``cap_hit_strip_view`` once per mount so the upsell
 * funnel can correlate impression → CTA click → checkout.
 */
"use client";

import { useTranslations } from "next-intl";
import * as React from "react";

import { type Plan, usePlan } from "@/lib/plan";
import { UpgradeAnchor } from "@/components/upsell/UpgradeAnchor";
import { track } from "@/lib/analytics";

export interface CapHitStripProps {
  /** Base metric to watch (`'score.rescore'`, `'agent.start'`, …).
   *  ``capRemaining`` is read from `usePlan()` which mirrors the
   *  backend's tier-resolved value. */
  metric: string;
  /** Plan to suggest as the upgrade target. ``free`` users see
   *  ``plus``; ``plus`` users see ``pro``. Pass explicitly so the
   *  caller can tune the moment per surface. */
  suggestedPlan: Plan;
  /** Total cap for the day on the caller's plan, used for the "{N} of
   *  {total} left today" copy. ``null`` = unlimited and short-circuits
   *  the strip entirely. */
  capTotal?: number | null;
  /** Optional className for the wrapper (sticky / shadow / etc.). */
  className?: string;
}

/** Format a Date for the user's locale into a short HH:MM string. */
function formatResetTime(when: Date): string {
  try {
    return new Intl.DateTimeFormat(undefined, {
      hour: "2-digit",
      minute: "2-digit",
    }).format(when);
  } catch {
    const hh = String(when.getHours()).padStart(2, "0");
    const mm = String(when.getMinutes()).padStart(2, "0");
    return `${hh}:${mm}`;
  }
}

/** MT-305 reset-promise sub-line. Surfaces "Today's shortlist done.
 *  New roles tomorrow at HH:MM." when remaining = 0; otherwise
 *  "{N} of {total} left today · next batch HH:MM."
 *
 *  MT-612: every literal moves to ``app.cap_hit_strip.*`` so the
 *  Hebrew / Russian / Spanish / Polish operator does not see the
 *  English fallback on the canonical upsell impression.
 */
function ResetPromise({
  remaining,
  capTotal,
  resetAt,
}: {
  remaining: number;
  capTotal: number | null | undefined;
  resetAt: Date;
}): React.ReactElement {
  const t = useTranslations("app.cap_hit_strip");
  const time = formatResetTime(resetAt);
  if (remaining <= 0) {
    return (
      <p className="text-sm font-medium text-foreground">
        {t("today_done")}{" "}
        <span className="text-muted-foreground">
          {t("tomorrow_at", { time })}
        </span>
      </p>
    );
  }
  if (!capTotal || !Number.isFinite(capTotal)) {
    return (
      <p className="text-sm font-medium text-foreground">
        {t("next_batch_at", { time })}
      </p>
    );
  }
  return (
    <p className="text-sm font-medium text-foreground">
      {t("n_of_total_left", { remaining, capTotal })}
      <span className="text-muted-foreground">
        {" "}
        {t("next_batch_suffix", { time })}
      </span>
    </p>
  );
}

/** Render the cap-hit anchor strip. The caller is responsible for
 *  deciding *when* to mount it (e.g. ``≥80% of the daily window
 *  spent`` per MT-08): rendering it at all means "the anchor copy
 *  applies right now." This component only enforces two invariants:
 *
 *    - Skip if ``usePlan()`` hasn't resolved yet (avoids flashing the
 *      anchor on a Pro user mid-load).
 *    - Skip if the metric is unbounded for this tier (``capRemaining``
 *      returns ``Infinity``) — Pro users have no cap to hit so the
 *      strip is dead weight. */
export function CapHitStrip({
  metric,
  suggestedPlan,
  capTotal,
  className,
}: CapHitStripProps): React.ReactElement | null {
  const { plan, ready, capRemaining, nextResetAt } = usePlan();
  const remaining = capRemaining(metric);

  // Fire `cap_hit_strip_view` once per logical impression so the
  // funnel can attribute click-through.
  React.useEffect(() => {
    if (!ready) return;
    if (!Number.isFinite(remaining)) return;
    track({
      name: "cap_hit_strip_view",
      props: { metric, suggestedPlan },
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fire on (metric, suggestedPlan) impression
  }, [ready, metric, suggestedPlan]);

  if (!ready) return null;
  // Unbounded metric (Pro tier) — no cap to surface, render nothing.
  if (!Number.isFinite(remaining)) return null;
  return (
    <div data-strip="cap-hit" data-metric={metric} className={className}>
      <ResetPromise
        remaining={remaining}
        capTotal={capTotal ?? null}
        resetAt={nextResetAt}
      />
      <div className="mt-1 text-xs text-muted-foreground">
        <UpgradeAnchor
          suggestedPlan={suggestedPlan}
          scenario={
            plan === "free" ? "cap_hit_free_to_plus" : "cap_hit_plus_to_pro"
          }
        />
      </div>
    </div>
  );
}

export default CapHitStrip;
