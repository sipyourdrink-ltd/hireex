/**
 * Unit tests for the new data-table primitives module (MT-873 MVP).
 *
 * Drives the TanStack `useReactTable` runtime via its tableCore API
 * instead of mounting React, because the project's vitest config
 * targets the node environment and `@testing-library/react` is not in
 * the dependency tree. The same APIs that the `<DataTable />`
 * component uses internally — `getCoreRowModel`, `getSortedRowModel`,
 * `getPaginationRowModel` — back this test, so the assertions cover
 * the behaviour the rendered table exposes to users.
 *
 * The accompanying `compareBy` / `paginateRows` helpers are spot-
 * checked too so the pure-function paths a server-paginated caller
 * relies on stay covered.
 */
import {
  createTable,
  getCoreRowModel,
  getPaginationRowModel,
  getSortedRowModel,
  type ColumnDef,
  type Table,
  type TableOptionsResolved,
  type TableState,
  type Updater,
} from "@tanstack/react-table";
import { describe, expect, it } from "vitest";

import {
  compareBy,
  paginateRows,
  type SortDescriptor,
} from "@/lib/data-table";

interface Row {
  id: number;
  name: string;
  score: number;
}

const ROWS: Row[] = [
  { id: 1, name: "alpha", score: 30 },
  { id: 2, name: "bravo", score: 10 },
  { id: 3, name: "charlie", score: 50 },
  { id: 4, name: "delta", score: 20 },
  { id: 5, name: "echo", score: 40 },
];

const COLUMNS: ColumnDef<Row, unknown>[] = [
  { id: "name", accessorKey: "name", header: "Name" },
  { id: "score", accessorKey: "score", header: "Score" },
];

/**
 * Build a TanStack table with the same wiring `<DataTable />` uses
 * internally, but headless so the test can drive state directly.
 *
 * `createTable` expects a fully-resolved options bag with every hook
 * filled in — the React adapter normally takes care of that, but in a
 * Node test we wire the minimum stubs (`onStateChange`,
 * `renderFallbackValue`, etc.) by hand so the model still mounts.
 */
function buildTable(initialState: Partial<TableState>): Table<Row> {
  const apply = <T,>(updater: Updater<T>, prev: T): T =>
    typeof updater === "function" ? (updater as (old: T) => T)(prev) : updater;

  const stateRef: TableState = {
    ...({} as TableState),
    ...(initialState as TableState),
  };

  const options: TableOptionsResolved<Row> = {
    data: ROWS,
    columns: COLUMNS,
    state: {},
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getPaginationRowModel: getPaginationRowModel(),
    onStateChange: () => {
      /* state is owned by this closure */
    },
    renderFallbackValue: null,
  };

  const table = createTable<Row>(options);
  Object.assign(stateRef, table.initialState, initialState);
  table.setOptions((prev) => ({
    ...prev,
    state: stateRef,
    onSortingChange: (updater) => {
      stateRef.sorting = apply(updater, stateRef.sorting);
      table.setOptions((p) => ({ ...p, state: { ...stateRef } }));
    },
    onPaginationChange: (updater) => {
      stateRef.pagination = apply(updater, stateRef.pagination);
      table.setOptions((p) => ({ ...p, state: { ...stateRef } }));
    },
  }));
  return table;
}

describe("data-table primitives — sort behaviour", () => {
  it("sorts rows ascending by the configured column", () => {
    const table = buildTable({
      sorting: [{ id: "score", desc: false }],
      pagination: { pageIndex: 0, pageSize: 50 },
    });
    const ordered = table.getRowModel().rows.map((row) => row.original.score);
    expect(ordered).toEqual([10, 20, 30, 40, 50]);
  });

  it("flips order when desc is set", () => {
    const table = buildTable({
      sorting: [{ id: "score", desc: true }],
      pagination: { pageIndex: 0, pageSize: 50 },
    });
    const ordered = table.getRowModel().rows.map((row) => row.original.score);
    expect(ordered).toEqual([50, 40, 30, 20, 10]);
  });

  it("compareBy helper handles strings via localeCompare", () => {
    const cmp = compareBy<Row>((row) => row.name, "asc");
    const sorted = [...ROWS].sort(cmp).map((row) => row.name);
    expect(sorted).toEqual(["alpha", "bravo", "charlie", "delta", "echo"]);
  });
});

describe("data-table primitives — pagination behaviour", () => {
  it("emits only the rows on the current page", () => {
    const table = buildTable({
      pagination: { pageIndex: 0, pageSize: 2 },
    });
    expect(table.getPageCount()).toBe(3);
    expect(
      table.getRowModel().rows.map((row) => row.original.id),
    ).toEqual([1, 2]);
  });

  it("advances to the next page when nextPage() is called", () => {
    const table = buildTable({
      pagination: { pageIndex: 0, pageSize: 2 },
    });
    table.nextPage();
    expect(table.getState().pagination.pageIndex).toBe(1);
    expect(
      table.getRowModel().rows.map((row) => row.original.id),
    ).toEqual([3, 4]);
  });

  it("paginateRows helper clamps a stale pageIndex onto the last page", () => {
    const slice = paginateRows(ROWS, { pageIndex: 99, pageSize: 2 });
    expect(slice.map((row) => row.id)).toEqual([5]);
  });
});

describe("data-table primitives — sort + pagination compose", () => {
  it("paginates against the sorted row order", () => {
    const table = buildTable({
      sorting: [{ id: "score", desc: false }],
      pagination: { pageIndex: 1, pageSize: 2 },
    });
    expect(
      table.getRowModel().rows.map((row) => row.original.score),
    ).toEqual([30, 40]);
  });

  it("SortDescriptor type stays exported for caller composition", () => {
    const descriptor: SortDescriptor = { id: "score", direction: "desc" };
    expect(descriptor.direction).toBe("desc");
  });
});
