/* MT-10 — Triage row-actions affordance.
 *
 * Three icon-only buttons (Apply / Skip / Save) that each swap to a
 * lowercase label on hover via Tailwind `group-hover:`. Icon and label
 * are never visible at the same time — the "non-cluttered Apple feel"
 * the ticket calls for. Lucide icons (already a dependency).
 */
"use client";

import { Bookmark, Check, X } from "lucide-react";
import * as React from "react";

import { cn } from "@/lib/utils";

export type RowAction = "apply" | "skip" | "save";

export interface RowActionsProps {
  onApply: () => void;
  onSkip: () => void;
  onSave: () => void;
  /** Optional className appended to the wrapper. */
  className?: string;
  /** Set true to render the buttons disabled (used by the daily-cap
   *  exhausted state — buttons stay visible but inert). */
  disabled?: boolean;
}

const ACTIONS: ReadonlyArray<{
  key: RowAction;
  label: string;
  Icon: typeof Check;
}> = [
  { key: "apply", label: "apply", Icon: Check },
  { key: "skip", label: "skip", Icon: X },
  { key: "save", label: "save", Icon: Bookmark },
] as const;

/** Three-action row affordance for the MT-10 triage list. */
export function RowActions({
  onApply,
  onSkip,
  onSave,
  className,
  disabled,
}: RowActionsProps): React.ReactElement {
  const handlers: Record<RowAction, () => void> = {
    apply: onApply,
    skip: onSkip,
    save: onSave,
  };
  return (
    <div
      role="group"
      aria-label="Row actions"
      className={cn("flex items-center gap-1.5", className)}
    >
      {ACTIONS.map(({ key, label, Icon }) => (
        <button
          key={key}
          type="button"
          onClick={handlers[key]}
          aria-label={label}
          disabled={disabled}
          // ``group`` enables the per-icon hover swap. The label and
          // icon are absolute-positioned siblings so the button keeps a
          // fixed footprint regardless of state.
          className={cn(
            "group relative size-8 rounded-full border border-transparent",
            "text-muted-foreground transition-colors",
            "hover:border-border hover:text-foreground",
            "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
            "disabled:cursor-not-allowed disabled:opacity-40",
          )}
        >
          <Icon
            aria-hidden
            className="absolute inset-0 m-auto size-4 transition-opacity group-hover:opacity-0"
          />
          <span
            aria-hidden
            className={cn(
              "pointer-events-none absolute inset-0 grid place-items-center",
              "text-[11px] lowercase opacity-0 transition-opacity",
              "group-hover:opacity-100",
            )}
          >
            {label}
          </span>
        </button>
      ))}
    </div>
  );
}

export default RowActions;
