/* MT-307 — sub-tab strip rendered at the top of /history. Each pill is
 * a `<Link>` to ``/history?status=<state>`` so the URL is the source of
 * truth and deep links / refresh / browser-back all work. The pill
 * labels reuse the existing sidebar i18n keys so non-EN locales pick up
 * the translation without a new message file. */
"use client";

import Link from "next/link";
import { useTranslations } from "next-intl";

import { cn } from "@/lib/utils";

/** Sub-tabs surfaced under /history. Order mirrors the priority a user
 *  asks "where did this go?" in: applied first, then skipped, etc. */
export const HISTORY_STATUSES = [
  "applied",
  "skipped",
  "rejected",
  "archived",
] as const;

export type HistoryStatus = (typeof HISTORY_STATUSES)[number];

/** Title rendered by the page heading + by the page <title>. The
 *  matching i18n key lives in ``app.sidebar`` so the lookup tree is
 *  shared with the rail.
 *
 *  MT-612: kept as English fallbacks for SSR-side title generation
 *  paths that don't have access to ``getTranslations`` synchronously
 *  (e.g. legacy unit tests). Production rendering now resolves every
 *  visible string through ``useTranslations``.
 */
export const HISTORY_LABELS: Record<HistoryStatus, string> = {
  applied: "Applied",
  skipped: "Skipped",
  rejected: "Rejected",
  archived: "Archived",
};

export interface HistoryTabsProps {
  active: HistoryStatus;
}

export default function HistoryTabs({ active }: HistoryTabsProps) {
  const t = useTranslations("app.sidebar");
  const a = useTranslations("app.a11y");
  return (
    <nav
      role="tablist"
      aria-label={a("history_subtabs")}
      className="flex items-center gap-1 overflow-x-auto rounded-lg border border-border bg-muted/30 p-1"
    >
      {HISTORY_STATUSES.map((status) => {
        const isActive = active === status;
        return (
          <Link
            key={status}
            href={`/history?status=${status}`}
            role="tab"
            aria-selected={isActive}
            className={cn(
              "shrink-0 rounded-md px-3 py-1.5 text-sm font-medium transition",
              isActive
                ? "bg-background text-foreground shadow-sm"
                : "text-muted-foreground hover:bg-background/50 hover:text-foreground",
            )}
          >
            {t(status)}
          </Link>
        );
      })}
    </nav>
  );
}
