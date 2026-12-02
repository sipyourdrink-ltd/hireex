"use client";

/**
 * FastTooltip — zero-dep, CSS-only hover/focus tooltip primitive.
 *
 * Why bespoke instead of shadcn / Radix Tooltip: Radix' default open delay
 * (~500 ms) makes inline "?" glyphs feel broken and the user explicitly
 * rejected it. This renders an absolute-positioned bubble that toggles
 * between `opacity-0` and `opacity-100` via `group-hover` /
 * `group-focus-within` with a 100 ms transition — no runtime JS, no extra
 * dependency, and it stays snappy even at 200 rows.
 *
 * Shapes:
 *   ┌─ FastTooltip (wrapper) ────────────────────────────────────────┐
 *   │ Wraps children in a `group relative` span. Appends the bubble  │
 *   │ as a sibling. Handles touch (long-press 400 ms opens, tap      │
 *   │ outside closes) and wires `aria-describedby` on the wrapper.   │
 *   └────────────────────────────────────────────────────────────────┘
 *   ┌─ FastTooltipBubble (slot) ─────────────────────────────────────┐
 *   │ Just the bubble. Use when the `.group` host exists elsewhere   │
 *   │ (e.g. a StatsStrip cell that wants the whole cell to trigger). │
 *   │ Caller wires `aria-describedby` themselves.                    │
 *   └────────────────────────────────────────────────────────────────┘
 *
 * Touch support (wrapper only): taps toggle the bubble open for
 * ``touchHoldMs`` ms, or until the user taps outside. A long-press
 * (≥ ``longPressMs``) keeps the bubble latched open until tap-outside.
 * This matches the ticket requirement of "long-press 400 ms opens; tap
 * outside closes" without breaking the zero-JS hover path.
 *
 * A11y: role="tooltip" + deterministic id on the bubble so callers can
 * wire `aria-describedby`. Wrapper mode wires it automatically.
 */

import * as React from "react";

import { cn } from "@/lib/utils";

type Side = "top" | "bottom";
type Align = "left" | "right";

// Shared CSS: opacity-0 default, opacity-100 on group-hover /
// group-focus-within / data-tip-open="true" (touch latch). Translate
// a tiny bit for the reveal so the motion is noticeable without
// causing layout shift (bubble is position:absolute, so nothing
// reflows). Bottom side flips translate direction.
//
// MT-968: every group-relation classifier is scoped to ``/fasttooltip``
// (Tailwind 3.2+ named groups). Without the scope, ANY ancestor that
// happens to use ``className="group ..."`` (e.g. the ``<details>``
// wrapper on /admin/pricing — see ``pricing-client.tsx::PlanSection``)
// also satisfies ``.group:hover &``, so hovering anywhere inside that
// ``<details>`` lit up every (i) chip simultaneously. Named groups bind
// the rule to the FastTooltip's own host element only, isolating each
// chip regardless of how many unrelated ``.group`` ancestors sit above.
const BUBBLE_BASE =
  "pointer-events-none absolute z-20 max-w-[260px] rounded-md border border-border bg-popover " +
  "px-2.5 py-1.5 text-[11px] font-normal normal-case leading-snug tracking-normal " +
  "text-popover-foreground shadow-md " +
  "opacity-0 transition-[opacity,transform] duration-150 ease-out " +
  "group-hover/fasttooltip:opacity-100 group-focus-within/fasttooltip:opacity-100 " +
  "group-data-[tip-open=true]/fasttooltip:opacity-100";

const BUBBLE_TOP =
  "bottom-full mb-1.5 translate-y-0.5 group-hover/fasttooltip:translate-y-0 " +
  "group-focus-within/fasttooltip:translate-y-0 group-data-[tip-open=true]/fasttooltip:translate-y-0";

const BUBBLE_BOTTOM =
  "top-full mt-1.5 -translate-y-0.5 group-hover/fasttooltip:translate-y-0 " +
  "group-focus-within/fasttooltip:translate-y-0 group-data-[tip-open=true]/fasttooltip:translate-y-0";

function bubbleSideClass(side: Side): string {
  return side === "top" ? BUBBLE_TOP : BUBBLE_BOTTOM;
}

function bubbleAlignClass(align: Align): string {
  return align === "right" ? "right-0" : "left-0";
}

export interface FastTooltipBubbleProps {
  /** Stable id so the trigger can wire `aria-describedby={id}`. */
  id: string;
  /** Tooltip body. Kept as ReactNode so callers can render richer layouts
   *  (used by TierRingHoverSummary).  */
  children: React.ReactNode;
  /** Anchor side relative to the group host. Default: "bottom". */
  side?: Side;
  /** Horizontal anchor relative to the group host. Default: "left". */
  align?: Align;
  /** Extra classes appended to the bubble — use sparingly for sizing. */
  className?: string;
}

/**
 * Renders just the absolute-positioned bubble. The caller must wrap
 * this in a `.group relative` host and wire `aria-describedby` on the
 * visible trigger (the same element or a descendant). Used by
 * StatsStrip where the whole cell is the trigger surface.
 */
export function FastTooltipBubble({
  id,
  children,
  side = "bottom",
  align = "left",
  className,
}: FastTooltipBubbleProps) {
  return (
    <span
      id={id}
      role="tooltip"
      className={cn(
        BUBBLE_BASE,
        bubbleSideClass(side),
        bubbleAlignClass(align),
        className,
      )}
    >
      {children}
    </span>
  );
}

export interface FastTooltipProps {
  /** Stable id; wired into `aria-describedby` on the wrapper automatically. */
  id: string;
  /** Tooltip body. */
  content: React.ReactNode;
  /** Anchor side relative to the trigger wrapper. Default: "bottom". */
  side?: Side;
  /** Horizontal anchor relative to the trigger wrapper. Default: "left". */
  align?: Align;
  /** Extra classes appended to the wrapper span. */
  className?: string;
  /** Extra classes appended to the bubble. */
  bubbleClassName?: string;
  /** Render as inline (default) or block — inline-block keeps icons
   *  from breaking the baseline. */
  as?: "span" | "div";
  /** Long-press threshold in ms for touch devices. Default 400. */
  longPressMs?: number;
  /** Children = the visible trigger. */
  children: React.ReactNode;
}

/**
 * FastTooltip — preferred wrapper API.
 *
 * Wraps its children in a `.group relative` host, renders the bubble,
 * wires `aria-describedby`, and handles touch long-press. Works both
 * for inline glyphs (default `span`) and for larger trigger surfaces
 * (`as="div"`).
 *
 * Example:
 *   <FastTooltip id="posting-tip" content="When the job was first posted.">
 *     <HelpCircle className="size-3" />
 *   </FastTooltip>
 */
export function FastTooltip({
  id,
  content,
  side = "bottom",
  align = "left",
  className,
  bubbleClassName,
  as = "span",
  longPressMs = 400,
  children,
}: FastTooltipProps) {
  const hostRef = React.useRef<HTMLElement | null>(null);
  const [open, setOpen] = React.useState(false);
  const pressTimer = React.useRef<ReturnType<typeof setTimeout> | null>(null);

  // Tap-outside closes the latched tooltip. We only attach the
  // listener while `open === true` so idle rows stay cheap.
  React.useEffect(() => {
    if (!open) return;
    const onDocPointer = (event: PointerEvent) => {
      const host = hostRef.current;
      if (!host) return;
      if (event.target instanceof Node && host.contains(event.target)) return;
      setOpen(false);
    };
    document.addEventListener("pointerdown", onDocPointer, { capture: true });
    return () =>
      document.removeEventListener("pointerdown", onDocPointer, { capture: true });
  }, [open]);

  // Long-press: start a timer on touchstart; clear it on touchend /
  // touchcancel / touchmove so a scroll gesture doesn't latch the
  // tooltip. After the threshold fires we set `open = true` which the
  // CSS reads via `data-tip-open`.
  const clearPress = React.useCallback(() => {
    if (pressTimer.current != null) {
      clearTimeout(pressTimer.current);
      pressTimer.current = null;
    }
  }, []);

  const onTouchStart = React.useCallback(() => {
    clearPress();
    pressTimer.current = setTimeout(() => {
      setOpen(true);
      pressTimer.current = null;
    }, longPressMs);
  }, [clearPress, longPressMs]);

  const onTouchEndOrCancel = React.useCallback(() => {
    clearPress();
  }, [clearPress]);

  // Guard against leaking the pending long-press timer if the
  // component unmounts mid-press (e.g. row re-renders between
  // touchstart and the 400 ms threshold).
  React.useEffect(() => {
    return () => clearPress();
  }, [clearPress]);

  const Tag = as === "div" ? "div" : "span";

  return (
    <Tag
      ref={hostRef as React.RefObject<HTMLDivElement & HTMLSpanElement>}
      className={cn(
        // MT-968: use a NAMED group (``group/fasttooltip``) so the bubble's
        // hover/focus rules never get triggered by an ancestor that also
        // uses the unscoped ``group`` token (e.g. the ``<details>`` wrapper
        // on /admin/pricing). The bubble's tailwind classes use the
        // matching ``group-hover/fasttooltip:`` selector — see ``BUBBLE_*``.
        "group/fasttooltip relative",
        as === "span" ? "inline-flex" : "flex",
        className,
      )}
      aria-describedby={id}
      data-tip-open={open ? "true" : undefined}
      onTouchStart={onTouchStart}
      onTouchEnd={onTouchEndOrCancel}
      onTouchCancel={onTouchEndOrCancel}
      onTouchMove={onTouchEndOrCancel}
    >
      {children}
      <FastTooltipBubble
        id={id}
        side={side}
        align={align}
        className={bubbleClassName}
      >
        {content}
      </FastTooltipBubble>
    </Tag>
  );
}
