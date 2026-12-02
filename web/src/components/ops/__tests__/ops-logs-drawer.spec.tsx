/**
 * Unit tests for the live-logs drawer's pure helpers (MT-957).
 *
 * The drawer mounts a Radix Dialog + EventSource which need both a DOM
 * and live network — neither is available in the project's vitest
 * environment (node-only, no JSDOM). We therefore snapshot the
 * pure-functional row pipeline (``filterRows`` + ``formatRow``) on a
 * fixed 5-line input. The same helpers back the rendered drawer body,
 * so the snapshot is the source of truth for what the operator sees.
 */
import { describe, expect, it } from "vitest";

import {
  filterRows,
  formatRow,
  type LogRow,
} from "@/components/ops/ops-logs-drawer";

const ROWS: ReadonlyArray<LogRow> = [
  {
    id: 1,
    run_id: 42,
    ts: "2026-05-01T12:00:00Z",
    level: "info",
    message: "started retention sweep",
  },
  {
    id: 2,
    run_id: 42,
    ts: "2026-05-01T12:00:01Z",
    level: "info",
    message: "scanned 100 rows",
  },
  {
    id: 3,
    run_id: 42,
    ts: "2026-05-01T12:00:02Z",
    level: "warn",
    message: "slow query: model_calls.cleanup",
  },
  {
    id: 4,
    run_id: 42,
    ts: "2026-05-01T12:00:03Z",
    level: "error",
    message: "boom: deadlock detected",
  },
  {
    id: 5,
    run_id: 42,
    ts: "2026-05-01T12:00:04Z",
    level: "info",
    message: "finished",
  },
];

describe("ops-logs-drawer formatRow snapshot (5 rows)", () => {
  it("renders each row in HH:MM:SS LVL message form", () => {
    const formatted = ROWS.map(formatRow);
    expect(formatted).toMatchInlineSnapshot(`
      [
        "12:00:00 INFO  started retention sweep",
        "12:00:01 INFO  scanned 100 rows",
        "12:00:02 WARN  slow query: model_calls.cleanup",
        "12:00:03 ERROR boom: deadlock detected",
        "12:00:04 INFO  finished",
      ]
    `);
  });
});

describe("ops-logs-drawer filterRows", () => {
  it("returns every row when level=all and search is empty", () => {
    expect(filterRows(ROWS, "all", "")).toHaveLength(5);
  });

  it("narrows to one row when level=warn", () => {
    const warns = filterRows(ROWS, "warn", "");
    expect(warns).toHaveLength(1);
    expect(warns[0].level).toBe("warn");
  });

  it("filters by free-text search across message column", () => {
    const matches = filterRows(ROWS, "all", "deadlock");
    expect(matches).toHaveLength(1);
    expect(matches[0].id).toBe(4);
  });

  it("composes level + search filters", () => {
    const out = filterRows(ROWS, "info", "finished");
    expect(out.map((r) => r.id)).toEqual([5]);
  });

  it("treats search as case-insensitive", () => {
    const a = filterRows(ROWS, "all", "RETENTION");
    const b = filterRows(ROWS, "all", "retention");
    expect(a.map((r) => r.id)).toEqual(b.map((r) => r.id));
    expect(a).toHaveLength(1);
  });
});
