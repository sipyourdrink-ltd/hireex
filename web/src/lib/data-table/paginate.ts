/**
 * Pure pagination math used by the data-table primitives (MT-873).
 *
 * Lives outside the React tree so it can be reused from server-side
 * code paths (URL builders, RSC props) without dragging the table
 * runtime in. Matches the slice convention TanStack Table uses
 * internally so swapping between client- and server-paginated tables
 * stays a one-line change.
 */

/** Pagination input the table primitives consume. */
export interface PageState {
  /** Zero-based page index. */
  pageIndex: number;
  /** Rows per page; must be >= 1. */
  pageSize: number;
}

/** Resolved range over a row collection. */
export interface PageSlice {
  /** Inclusive start index in the source row array. */
  start: number;
  /** Exclusive end index in the source row array. */
  end: number;
  /** Total page count given the row count and page size. */
  pageCount: number;
}

/**
 * Compute the slice bounds + page count for a given page state.
 *
 * Clamps `pageIndex` into `[0, pageCount-1]` so a stale URL param
 * pointing past the last page renders the final page instead of an
 * empty body. Returns `pageCount = 1` for empty datasets to keep
 * pagination UI rendering a stable "1 / 1" label.
 */
export function resolvePageSlice(
  rowCount: number,
  state: PageState,
): PageSlice {
  const pageSize = Math.max(1, Math.floor(state.pageSize));
  const pageCount = Math.max(1, Math.ceil(rowCount / pageSize));
  const pageIndex = Math.min(Math.max(0, state.pageIndex), pageCount - 1);
  const start = pageIndex * pageSize;
  const end = Math.min(rowCount, start + pageSize);
  return { start, end, pageCount };
}

/**
 * Slice a row array down to the rows visible on the requested page.
 *
 * Wraps {@link resolvePageSlice} so callers without a pre-built table
 * model (e.g. unit tests, lightweight list views) can paginate a raw
 * array in one call.
 */
export function paginateRows<T>(rows: readonly T[], state: PageState): T[] {
  const { start, end } = resolvePageSlice(rows.length, state);
  return rows.slice(start, end);
}
