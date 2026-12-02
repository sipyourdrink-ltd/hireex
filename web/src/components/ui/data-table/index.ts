/**
 * Barrel for the data-table primitive module (MT-873).
 *
 * Re-exports the slim, well-typed primitives. Callers that want the
 * richer table (density toggle, column resize, context menu) should
 * keep importing from `@/components/ui/data-table.tsx` until that
 * module is folded into this package in a follow-up ticket.
 */
export { DataTable, type DataTableRow } from "./table";
export { DataTablePagination } from "./pagination";
export { DataTableSortHeader } from "./sort-header";
export {
  SelectAllCheckbox,
  SelectRowCheckbox,
} from "./selection-checkbox";
export { DataTableEmptyState } from "./empty-state";
export { DataTableLoadingSkeleton } from "./loading-skeleton";
