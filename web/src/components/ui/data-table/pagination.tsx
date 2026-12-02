"use client";

/**
 * Data-table pagination control (MT-873 MVP).
 *
 * Thin wrapper around the existing `web/src/components/ui/pagination`
 * primitives. Reads page state out of a TanStack `Table` instance and
 * renders prev/next + a "page X of Y" label. Page-size selection +
 * jump-to-page are intentionally deferred to the follow-up tickets so
 * the MVP stays small and focused.
 */

import type { Table } from "@tanstack/react-table";

import {
  Pagination,
  PaginationContent,
  PaginationItem,
  PaginationNext,
  PaginationPrevious,
} from "@/components/ui/pagination";
import { cn } from "@/lib/utils";

interface DataTablePaginationProps<TData> {
  /** TanStack table instance the controls bind to. */
  table: Table<TData>;
  /** Optional outer className. */
  className?: string;
}

/**
 * Render the prev/next pagination control for a TanStack table.
 *
 * Disables the prev/next links via `aria-disabled` + a stopped
 * onClick so keyboard users still see the buttons but cannot trigger
 * past the boundary. The `<a>` href is `#` because the underlying
 * `<PaginationLink />` primitive renders a native anchor.
 */
export function DataTablePagination<TData>({
  table,
  className,
}: DataTablePaginationProps<TData>) {
  const pageIndex = table.getState().pagination.pageIndex;
  const pageCount = Math.max(1, table.getPageCount());
  const canPrev = table.getCanPreviousPage();
  const canNext = table.getCanNextPage();

  return (
    <div
      className={cn(
        "flex items-center justify-between gap-3 px-2 py-2",
        className,
      )}
    >
      <span className="text-xs text-muted-foreground">
        Page {pageIndex + 1} of {pageCount}
      </span>
      <Pagination className="m-0 w-auto">
        <PaginationContent>
          <PaginationItem>
            <PaginationPrevious
              href="#"
              aria-disabled={!canPrev}
              className={cn(!canPrev && "pointer-events-none opacity-50")}
              onClick={(event) => {
                event.preventDefault();
                if (canPrev) table.previousPage();
              }}
            />
          </PaginationItem>
          <PaginationItem>
            <PaginationNext
              href="#"
              aria-disabled={!canNext}
              className={cn(!canNext && "pointer-events-none opacity-50")}
              onClick={(event) => {
                event.preventDefault();
                if (canNext) table.nextPage();
              }}
            />
          </PaginationItem>
        </PaginationContent>
      </Pagination>
    </div>
  );
}
