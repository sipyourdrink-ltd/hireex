/* MT-307 — /history collapses Applied / Skipped / Rejected / Archived
 * into a single destination with a horizontal tab strip. The four old
 * routes still resolve (so existing bookmarks work), but the sidebar
 * now points everyone here so the primary nav is three items instead of
 * six. Default tab: Applied — the most-asked "where did my apps go?"
 * question. */
import { Suspense } from "react";

import { JobsPageClient } from "@/app/[locale]/(main)/_components/jobs-page-client";
import { HiringFunnel } from "@/components/stats/hiring-funnel";
import HistoryTabs, {
  type HistoryStatus,
  HISTORY_STATUSES,
  HISTORY_LABELS,
} from "@/app/[locale]/(main)/history/_components/history-tabs";

interface HistoryPageProps {
  searchParams?: Promise<{ status?: string }>;
}

/** Resolve ``?status=`` to a known sub-tab; default to ``applied``. */
function pickStatus(raw: string | undefined): HistoryStatus {
  if (!raw) return "applied";
  const lower = raw.toLowerCase();
  return (HISTORY_STATUSES as readonly string[]).includes(lower)
    ? (lower as HistoryStatus)
    : "applied";
}

export default async function HistoryPage({ searchParams }: HistoryPageProps) {
  const params = (await searchParams) ?? {};
  const status = pickStatus(params.status);
  return (
    <div className="grid gap-4">
      <HistoryTabs active={status} />
      <HiringFunnel compact />
      <Suspense fallback={null}>
        <JobsPageClient lockAction={status} title={HISTORY_LABELS[status]} />
      </Suspense>
    </div>
  );
}
