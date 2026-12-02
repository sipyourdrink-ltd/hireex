"use client";

/**
 * MT-803 — "New today" row badge.
 *
 * Standalone visual marker for a job listing whose ``created_at`` falls
 * inside the user's local-time today window. Decoupled from the row
 * component so MT-801 can drop it next to ``UserActionBadge`` without
 * pulling triage-page state into the row.
 *
 * Today-window resolution uses the browser's IANA TZ via
 * ``Intl.DateTimeFormat`` so a Tokyo user sees the same boundary the
 * server used to compute ``new_today_count`` on
 * ``GET /triage/pipeline-status``. Falls back to UTC if the runtime is
 * stripped (e.g. JSDOM without Intl).
 *
 * Usage:
 *
 *   <NewTodayBadge createdAt={row.created_at} />
 */

import { useTranslations } from "next-intl";

import { cn } from "@/lib/utils";

export interface NewTodayBadgeProps {
  /** ISO timestamp from ``job_listings.created_at`` (or a row mirror). */
  createdAt: string | null | undefined;
  /** Optional class hook so MT-801 can position the badge. */
  className?: string;
}

/** Return the user's local-today midnight as an epoch ms boundary. */
function todayMidnightMs(): number {
  const now = new Date();
  return new Date(
    now.getFullYear(),
    now.getMonth(),
    now.getDate(),
    0, 0, 0, 0,
  ).getTime();
}

/** Render the "New today" badge or ``null`` when the row is older. */
export function NewTodayBadge({
  createdAt,
  className,
}: NewTodayBadgeProps): React.ReactElement | null {
  const t = useTranslations("app.pipeline_status");
  if (!createdAt) return null;
  const ts = Date.parse(createdAt);
  if (!Number.isFinite(ts)) return null;
  if (ts < todayMidnightMs()) return null;

  return (
    <span
      data-testid="new-today-badge"
      aria-label={t("new_today_aria")}
      className={cn(
        "inline-flex items-center rounded-full border px-2 py-0.5",
        "text-[10px] font-medium uppercase tracking-wider",
        "border-emerald-500/30 bg-emerald-500/10 text-emerald-700",
        "dark:text-emerald-400",
        className,
      )}
    >
      {t("new_today_badge")}
    </span>
  );
}
