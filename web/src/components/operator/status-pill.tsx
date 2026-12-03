"use client";

import React from "react";

export type CalmTone = "neutral" | "positive" | "warning";

/**
 * Calm status pill following UI Rules §1 & Functional List global rules:
 * - idle, disabled, queued, deactivated, and not_checked use neutral colours.
 * - warning colour is reserved strictly for failures that need action.
 */
export function StatusPill({
  label,
  tone = "neutral",
}: {
  label: string;
  tone?: CalmTone;
}) {
  const classes =
    tone === "warning"
      ? "border-amber-600/40 bg-amber-500/10 text-amber-900 dark:border-amber-400/40 dark:bg-amber-400/10 dark:text-amber-200"
      : tone === "positive"
        ? "border-primary/30 bg-accent text-accent-foreground"
        : "border-border bg-muted text-muted-foreground";

  return (
    <span
      data-status-tone={tone}
      className={`inline-flex items-center rounded-md border px-2 py-0.5 text-xs font-medium ${classes}`}
    >
      {label}
    </span>
  );
}
