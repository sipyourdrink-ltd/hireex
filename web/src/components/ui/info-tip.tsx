/* Small (i) icon that reveals contextual help on hover / focus / long-press.
 *
 * Historically this component wrapped shadcn's HoverCard (backed by
 * Radix) because the repo had no bespoke tooltip primitive. Per T-501
 * the repo now ships a single `FastTooltip` primitive, so this
 * component is a thin convenience around it — the ``(i)`` visual
 * shortcut for forms and settings.
 *
 * Behaviour unchanged for callers: hover reveals the bubble within
 * 150 ms, keyboard focus (tab onto the icon) opens it too, and
 * touch-screen long-press (≥ 400 ms) latches it until tap-outside. */
"use client";

import { Info } from "lucide-react";
import * as React from "react";

import { FastTooltip } from "@/components/ui/fast-tooltip";
import { cn } from "@/lib/utils";

type Side = "top" | "bottom";

interface InfoTipProps {
  content: React.ReactNode;
  /** FastTooltip supports top/bottom; legacy Side values left/right
   *  collapse to the nearest vertical anchor so callers that were
   *  previously hinting "right" / "left" still render readably. */
  side?: Side | "left" | "right";
  className?: string;
  "aria-label"?: string;
}

function normaliseSide(side: Side | "left" | "right"): Side {
  if (side === "top" || side === "bottom") return side;
  // Left / right fall back to the vertical orientation that leaves the
  // bubble within the viewport most of the time (forms + sidebars).
  return "top";
}

export function InfoTip({
  content,
  side = "top",
  className,
  "aria-label": ariaLabel = "More information",
}: InfoTipProps) {
  const reactId = React.useId();
  const id = `info-tip-${reactId.replace(/:/g, "")}`;
  return (
    <FastTooltip
      id={id}
      content={content}
      side={normaliseSide(side)}
      align="left"
      className={cn("align-middle", className)}
    >
      <button
        type="button"
        aria-label={ariaLabel}
        className="inline-flex items-center text-muted-foreground/60 transition-colors hover:text-muted-foreground focus-visible:text-muted-foreground focus-visible:outline-none"
      >
        <Info className="ml-1 inline size-3 shrink-0 cursor-help" aria-hidden />
      </button>
    </FastTooltip>
  );
}
