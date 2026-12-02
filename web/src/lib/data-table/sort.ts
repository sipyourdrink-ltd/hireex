/**
 * Sort helpers used by the data-table primitives (MT-873).
 *
 * Mirrors the shape of TanStack Table's `SortingState` so a caller
 * can drive both client-sorted (in-memory) and server-sorted
 * (manualSorting) tables from a single `SortDescriptor` value.
 */

/** Sort direction; `null` means "no sort applied". */
export type SortDirection = "asc" | "desc";

/** A single column sort entry. */
export interface SortDescriptor {
  /** Column id matching `ColumnDef.id`. */
  id: string;
  /** Direction; `desc` flips the comparator output. */
  direction: SortDirection;
}

/**
 * Generate a stable comparator for a row accessor.
 *
 * Strings compare via `localeCompare` so accented characters land
 * intuitively; numbers and booleans use natural ordering. Mixed-type
 * accessors fall back to `String()` coercion which keeps the sort
 * total even with messy data shapes.
 */
export function compareBy<T>(
  accessor: (row: T) => unknown,
  direction: SortDirection,
): (a: T, b: T) => number {
  const sign = direction === "desc" ? -1 : 1;
  return (a, b) => {
    const va = accessor(a);
    const vb = accessor(b);
    if (va == null && vb == null) return 0;
    if (va == null) return -1 * sign;
    if (vb == null) return 1 * sign;
    if (typeof va === "number" && typeof vb === "number") {
      return (va - vb) * sign;
    }
    if (typeof va === "boolean" && typeof vb === "boolean") {
      return (Number(va) - Number(vb)) * sign;
    }
    return String(va).localeCompare(String(vb)) * sign;
  };
}

/** Toggle the sort direction for a column id, cycling asc -> desc -> off. */
export function cycleSort(
  current: SortDescriptor | null,
  columnId: string,
): SortDescriptor | null {
  if (!current || current.id !== columnId) {
    return { id: columnId, direction: "asc" };
  }
  if (current.direction === "asc") {
    return { id: columnId, direction: "desc" };
  }
  return null;
}
