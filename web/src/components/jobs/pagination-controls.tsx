/* Offset-pagination footer for the /jobs table. Driven entirely by
 * `useJobsFilters()` so hit-the-back-button works out of the box. */
"use client";

import { ChevronLeft, ChevronRight } from "lucide-react";

import type { useJobsFilters } from "@/hooks/use-jobs-filters";

type JobsFilters = ReturnType<typeof useJobsFilters>;

const PAGE_SIZE_OPTIONS = [25, 50, 100, 200] as const;

interface Props {
  filters: JobsFilters;
  total: number;
  loading?: boolean;
}

export function PaginationControls({ filters, total, loading }: Props) {
  const pageSize = Math.max(1, filters.pageSize);
  const page = Math.max(0, filters.page);
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const clampedPage = Math.min(page, totalPages - 1);
  const startIdx = total === 0 ? 0 : clampedPage * pageSize + 1;
  const endIdx = Math.min((clampedPage + 1) * pageSize, total);

  const canPrev = clampedPage > 0 && !loading;
  const canNext = clampedPage + 1 < totalPages && !loading;

  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-t px-2 py-2 text-xs text-muted-foreground">
      <span>
        {total === 0
          ? "No results"
          : `Showing ${startIdx}-${endIdx} of ${total}`}
      </span>
      <div className="flex items-center gap-2">
        <label className="inline-flex items-center gap-1">
          <span>Rows</span>
          <select
            aria-label="Page size"
            className="rounded border bg-background px-1 py-0.5 text-xs"
            value={pageSize}
            onChange={(e) => filters.setPageSize(Number(e.target.value))}
          >
            {PAGE_SIZE_OPTIONS.map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>
        <div className="inline-flex items-center gap-1">
          {/* Text + icon beats icon-only on discoverability, and bumps the
              hit target to ~40px to match item 10 of the UX audit. */}
          <button
            type="button"
            aria-label="Previous page"
            disabled={!canPrev}
            onClick={() => filters.setPage(clampedPage - 1)}
            className="inline-flex h-10 min-w-10 items-center gap-1 rounded-md border px-3 text-xs disabled:opacity-40 hover:bg-accent"
          >
            <ChevronLeft className="size-3.5" />
            Prev
          </button>
          <span aria-live="polite" className="px-2">
            Page {clampedPage + 1} of {totalPages}
          </span>
          <button
            type="button"
            aria-label="Next page"
            disabled={!canNext}
            onClick={() => filters.setPage(clampedPage + 1)}
            className="inline-flex h-10 min-w-10 items-center gap-1 rounded-md border px-3 text-xs disabled:opacity-40 hover:bg-accent"
          >
            Next
            <ChevronRight className="size-3.5" />
          </button>
        </div>
      </div>
    </div>
  );
}
