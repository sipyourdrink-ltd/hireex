/* MT-08 — `<DisabledIfBelow>`: input wrapper that renders its child
 * `disabled`+`aria-disabled` when the caller's plan is below the
 * `min` threshold, and on first user interaction (`focus` or
 * `pointerdown`) reveals an inline `<UpgradeAnchor>` *next to* the
 * input — never a modal, never a portal, never a focus trap.
 *
 * Per ticket §8.b: "renders it `disabled` + `aria-disabled` if
 * `!hasFeature(plan)`, and on `pointerdown` / `focus` mounts an
 * `UpgradeAnchor` *next to* the input as a sibling — no portal, no
 * z-index fight, no focus trap."
 *
 * `UpgradeAnchor` + the 12 anchor copy strings ship in MT-06's
 * `web/src/components/upsell/UpgradeAnchor.tsx` and
 * `web/src/lib/upsell-copy.ts`. This module *consumes* them; if MT-06
 * hasn't merged yet in your branch, the anchor render will fail at
 * import time — the resolution is to merge MT-06 first, not to stub
 * a sibling here (per the MT-08 ticket's "DO NOT recreate" rule).
 */
"use client";

import * as React from "react";

import { type Plan, usePlan } from "@/lib/plan";

// TODO(post-MT-06-merge): the two imports below resolve once MT-06
// lands the upsell sibling files. They are referenced by name (not
// stubbed) per the MT-08 ticket workflow rule 5. The module path is
// stable; both ticket teams agreed on it during pre-ticket.md §11.6/8.
import { UpgradeAnchor } from "@/components/upsell/UpgradeAnchor";
import { type AnchorScenario } from "@/lib/upsell-copy";

export interface DisabledIfBelowProps {
  /** The minimum plan that may interact with the wrapped child. */
  min: Plan;
  /** Optional: the anchor scenario to surface. Defaults to
   *  ``"disabled_field"`` (the only one that makes sense for an
   *  input wrapper; ``cap_hit`` and ``scroll_end`` have their own
   *  surfaces — see the triage page). */
  scenario?: AnchorScenario;
  /** A single editable child (input / select / textarea / a custom
   *  control that supports the `disabled` prop). The wrapper clones
   *  the child and injects ``disabled`` + ``aria-disabled`` when the
   *  caller's plan is below ``min``. */
  children: React.ReactElement<{
    disabled?: boolean;
    "aria-disabled"?: boolean;
    onFocus?: React.FocusEventHandler;
    onPointerDown?: React.PointerEventHandler;
  }>;
  /** Optional className applied to the outer wrapper. */
  className?: string;
}

/** Wrap a single editable child; surface an inline upsell anchor on
 *  first interaction when the caller's plan is below ``min``.
 *
 *  Rendering contract:
 *  - When ``hasFeature(min)`` returns true, the child is rendered
 *    unchanged (zero overhead).
 *  - When false, the child is cloned with ``disabled`` and
 *    ``aria-disabled`` set to ``true``; a ``focus``/``pointerdown``
 *    on it sets local state to mount an ``<UpgradeAnchor>`` as a
 *    *sibling* below the input. The anchor is a `role="note"` (per
 *    §8.b: never `role="dialog"`).
 *  - The anchor stays mounted until the user navigates away — no
 *    close button, no auto-dismiss. Re-interactions re-mount it
 *    idempotently.
 */
export function DisabledIfBelow({
  min,
  scenario,
  children,
  className,
}: DisabledIfBelowProps): React.ReactElement {
  const { plan, hasFeature, ready } = usePlan();
  const [revealed, setRevealed] = React.useState(false);

  // While the proxy is in flight we render disabled to avoid a
  // flash-of-enabled-then-disabled. Tier-up edits start blocked and
  // unblock on data; tier-down edits never observe the up state.
  const blocked = !ready || !hasFeature(min);
  if (!blocked) {
    return <>{children}</>;
  }

  const onReveal = (): void => setRevealed(true);

  // Clone the child to inject disabled + the reveal hook. We chain
  // any pre-existing handlers so caller-supplied logic is preserved.
  const wrappedChild = React.cloneElement(children, {
    disabled: true,
    "aria-disabled": true,
    onFocus: (event: React.FocusEvent) => {
      onReveal();
      children.props.onFocus?.(event);
    },
    onPointerDown: (event: React.PointerEvent) => {
      onReveal();
      children.props.onPointerDown?.(event);
    },
  });

  return (
    <div
      className={className}
      data-disabled-if-below={min}
      data-current-plan={plan}
    >
      {wrappedChild}
      {revealed ? (
        <UpgradeAnchor
          suggestedPlan={min}
          scenario={
            scenario ??
            (plan === "free"
              ? "disabled_field_free_to_plus"
              : "disabled_field_plus_to_pro_weights")
          }
        />
      ) : null}
    </div>
  );
}

export default DisabledIfBelow;
