"use client";

import { Button } from "@/components/ui/button";

export interface SelectAllBannerProps {
  pageSize: number;
  total: number;
  selectAllMatching: boolean;
  onSelectAllMatching: () => void;
  onClear: () => void;
}

/**
 * Thin banner that sits above the table when the user has selected every
 * row on the current page AND there are more rows matching the filters on
 * other pages. Clicking "Select all N" escalates the selection from the
 * visible ids to a "matchAll + filters" payload the bulk mutations pick up.
 *
 * When `selectAllMatching` is already true we flip the banner into a
 * "Clear selection" hint so the user can back out without having to scroll
 * down to the action bar.
 */
export function SelectAllBanner({
  pageSize,
  total,
  selectAllMatching,
  onSelectAllMatching,
  onClear,
}: SelectAllBannerProps) {
  if (selectAllMatching) {
    return (
      <div className="flex items-center justify-between gap-3 rounded border border-primary/40 bg-primary/10 px-3 py-2 text-sm">
        <span>
          All <span className="tabular-nums font-medium">{total}</span> matching jobs are selected.
        </span>
        <Button size="sm" variant="ghost" onClick={onClear}>
          Clear selection
        </Button>
      </div>
    );
  }

  return (
    <div className="flex items-center justify-between gap-3 rounded border border-border bg-muted/40 px-3 py-2 text-sm">
      <span>
        Selected <span className="tabular-nums font-medium">{pageSize}</span> on this page. Select all{" "}
        <span className="tabular-nums font-medium">{total}</span> matching filters?
      </span>
      <Button size="sm" variant="outline" onClick={onSelectAllMatching}>
        Select all {total}
      </Button>
    </div>
  );
}
