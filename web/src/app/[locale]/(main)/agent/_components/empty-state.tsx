/* Shared empty-state tile for the /agent subsections.
 *
 *  Both the Queries and Probes pages render the same shape when their
 *  table is empty: a short title, one or two explanatory lines, and an
 *  optional link back to the Controls tab so the operator can start a
 *  hunt without hunting (heh) for the button.
 *
 *  Kept deliberately lightweight — no icons, no animation — so it renders
 *  cleanly at 320 px wide (mobile target per the ticket) and doesn't
 *  overshadow the real content when a hunt eventually populates the
 *  page. */
"use client";

import Link from "next/link";

import { cn } from "@/lib/utils";

export interface EmptyStateProps {
  title: string;
  body: string;
  actionHref?: string;
  actionLabel?: string;
  className?: string;
}

export function EmptyState({
  title,
  body,
  actionHref,
  actionLabel,
  className,
}: EmptyStateProps) {
  return (
    <div
      role="status"
      aria-live="polite"
      className={cn(
        "rounded-md border border-dashed border-border bg-card/40 px-4 py-8",
        "grid place-items-center gap-3 text-center",
        className,
      )}
    >
      <p className="text-sm font-semibold text-foreground">{title}</p>
      <p className="max-w-prose text-xs text-muted-foreground">{body}</p>
      {actionHref && actionLabel ? (
        <Link
          href={actionHref}
          className={cn(
            "inline-flex min-h-[44px] items-center justify-center rounded-md",
            "border border-border px-4 py-2 text-xs font-medium",
            "text-foreground transition-colors hover:bg-muted",
          )}
        >
          {actionLabel}
        </Link>
      ) : null}
    </div>
  );
}
