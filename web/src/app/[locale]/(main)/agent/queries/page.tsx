/* Queries subsection — filters, cursor pagination, CSV export (T-503).
 *
 *  Layout matches the ticket mock: a filter row (search, channel dropdown,
 *  intent dropdown, date range, Export CSV) sits above the standard
 *  `QueryTable`. Below the table a "Load older" button fetches the next
 *  page via the opaque `next_cursor` returned by the server; rows are
 *  accumulated across pages in local state so the operator can scroll
 *  the full history without the table blinking.
 *
 *  CSV export is client-side: we iterate the cursor until it's null
 *  (bounded at `CSV_MAX_PAGES` so a runaway history can't wedge the
 *  browser), concatenate the rows, and emit a Blob download.
 *
 *  Default sort is `fired_ts DESC` — the server already orders by
 *  `(fired_ts, id) DESC` so there's no client-side sort to worry about. */
"use client";

import { useCallback, useMemo, useState } from "react";

import { EmptyState } from "@/app/[locale]/(main)/agent/_components/empty-state";
import { QueryTable } from "@/components/agent/QueryTable";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { listQueries } from "@/lib/agent/api";
import type { QueryDTO } from "@/lib/agent/types";
import { cn } from "@/lib/utils";
import {
  useAgentQueries,
  useAgentQueryFacets,
} from "@/hooks/agent/useAgentQueries";

const PAGE_LIMIT = 50;
// Hard upper bound on the CSV walk. At 50 rows/page this caps the export
// at 100 k rows — more than any real hunt history and enough to keep a
// pathological session from freezing the tab.
const CSV_MAX_PAGES = 2000;

interface DateRange {
  since: string | null;
  until: string | null;
}

function toCsv(rows: QueryDTO[]): string {
  const header = [
    "fired_ts",
    "text",
    "intent",
    "channel",
    "yield_count",
    "cost_decay",
    "session_id",
  ];
  const escape = (value: unknown): string => {
    if (value == null) return "";
    const s = String(value);
    if (/[",\n]/.test(s)) return `"${s.replace(/"/g, '""')}"`;
    return s;
  };
  const lines = [header.join(",")];
  for (const r of rows) {
    lines.push(
      [
        r.fired_ts ?? "",
        r.text,
        r.intent,
        r.channel,
        r.yield_count,
        r.cost_decay,
        r.session_id ?? "",
      ]
        .map(escape)
        .join(","),
    );
  }
  return lines.join("\n");
}

function downloadBlob(data: string, filename: string, mime: string) {
  const blob = new Blob([data], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  // Release the URL on the next tick so the download actually starts
  // before the revoke — some browsers cancel in-flight downloads when
  // the object URL disappears too quickly.
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

export default function AgentQueriesPage() {
  const [q, setQ] = useState("");
  const [channel, setChannel] = useState<string | null>(null);
  const [intent, setIntent] = useState<string | null>(null);
  const [range, setRange] = useState<DateRange>({ since: null, until: null });
  const [olderPages, setOlderPages] = useState<QueryDTO[][]>([]);
  const [cursorStack, setCursorStack] = useState<(string | null)[]>([]);
  const [exporting, setExporting] = useState(false);

  const resetPagination = useCallback(() => {
    setOlderPages([]);
    setCursorStack([]);
  }, []);

  const {
    data,
    isPending,
    isError,
    refetch,
    isFetching,
  } = useAgentQueries({
    limit: PAGE_LIMIT,
    channel,
    intent,
    q: q.trim() || null,
    since: range.since,
    until: range.until,
  });

  const facets = useAgentQueryFacets();

  const combined = useMemo<QueryDTO[]>(
    () => [...(data?.items ?? []), ...olderPages.flat()],
    [data?.items, olderPages],
  );

  const loadOlder = useCallback(async () => {
    const cursor =
      cursorStack.length === 0
        ? data?.next_cursor ?? null
        : cursorStack[cursorStack.length - 1];
    if (!cursor) return;
    const next = await listQueries({
      limit: PAGE_LIMIT,
      cursor,
      channel,
      intent,
      q: q.trim() || null,
      since: range.since,
      until: range.until,
    });
    setOlderPages((prev) => [...prev, next.items]);
    setCursorStack((prev) => [...prev, next.next_cursor ?? null]);
  }, [
    cursorStack,
    data?.next_cursor,
    channel,
    intent,
    q,
    range.since,
    range.until,
  ]);

  const canLoadOlder =
    cursorStack.length === 0
      ? Boolean(data?.next_cursor)
      : cursorStack[cursorStack.length - 1] != null;

  const exportCsv = useCallback(async () => {
    setExporting(true);
    try {
      const all: QueryDTO[] = [];
      let cursor: string | null | undefined = null;
      let pages = 0;
      do {
        const resp = await listQueries({
          limit: PAGE_LIMIT,
          cursor,
          channel,
          intent,
          q: q.trim() || null,
          since: range.since,
          until: range.until,
        });
        all.push(...resp.items);
        cursor = resp.next_cursor ?? null;
        pages += 1;
        if (pages >= CSV_MAX_PAGES) break;
      } while (cursor);
      const csv = toCsv(all);
      const stamp = new Date().toISOString().replace(/[:.]/g, "-");
      downloadBlob(csv, `agent-queries-${stamp}.csv`, "text/csv");
    } finally {
      setExporting(false);
    }
  }, [channel, intent, q, range.since, range.until]);

  const onFilterChange = useCallback(
    <T,>(setter: (v: T) => void) =>
      (next: T) => {
        resetPagination();
        setter(next);
      },
    [resetPagination],
  );

  const channelOptions = facets.data?.channels ?? [];
  const intentOptions = facets.data?.intents ?? [];

  return (
    <div className="grid gap-3">
      <div className="grid gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-sm font-semibold">Queries</h2>
          <span className="ml-auto flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <Badge variant="outline">{data?.total ?? 0} total</Badge>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => refetch()}
              className="min-h-[44px] sm:min-h-0"
            >
              Refresh
            </Button>
            <Button
              size="sm"
              variant="outline"
              onClick={exportCsv}
              disabled={exporting}
              className="min-h-[44px] sm:min-h-0"
            >
              {exporting ? "Exporting…" : "Export CSV"}
            </Button>
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Input
            value={q}
            placeholder="Search text"
            maxLength={128}
            onChange={(e) => onFilterChange(setQ)(e.target.value)}
            className="max-w-sm"
          />
          <FilterSelect
            label="Channel"
            value={channel}
            options={channelOptions}
            onChange={onFilterChange(setChannel)}
          />
          <FilterSelect
            label="Intent"
            value={intent}
            options={intentOptions}
            onChange={onFilterChange(setIntent)}
          />
          <label className="flex items-center gap-1 text-xs text-muted-foreground">
            Since
            <input
              type="date"
              value={range.since?.slice(0, 10) ?? ""}
              onChange={(e) =>
                onFilterChange(setRange)({
                  ...range,
                  since: e.target.value
                    ? new Date(e.target.value).toISOString()
                    : null,
                })
              }
              className="h-9 rounded-md border border-input bg-transparent px-2 text-sm"
            />
          </label>
          <label className="flex items-center gap-1 text-xs text-muted-foreground">
            Until
            <input
              type="date"
              value={range.until?.slice(0, 10) ?? ""}
              onChange={(e) =>
                onFilterChange(setRange)({
                  ...range,
                  until: e.target.value
                    ? new Date(e.target.value).toISOString()
                    : null,
                })
              }
              className="h-9 rounded-md border border-input bg-transparent px-2 text-sm"
            />
          </label>
          {(q || channel || intent || range.since || range.until) && (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => {
                setQ("");
                setChannel(null);
                setIntent(null);
                setRange({ since: null, until: null });
                resetPagination();
              }}
            >
              Clear
            </Button>
          )}
        </div>
      </div>

      {isPending ? (
        <p className="text-xs text-muted-foreground">Loading queries…</p>
      ) : isError ? (
        <p className="text-xs text-destructive">Failed to load queries.</p>
      ) : combined.length === 0 ? (
        <EmptyState
          title="No queries yet."
          body="Every time the agent looks for jobs it writes a row here. Start a hunt from the Controls tab to begin."
          actionHref="/agent/controls"
          actionLabel="Open Controls"
        />
      ) : (
        <>
          <QueryTable queries={combined} />
          <div className="flex items-center justify-center py-2">
            <Button
              variant="outline"
              size="sm"
              onClick={loadOlder}
              disabled={!canLoadOlder || isFetching}
              className={cn("min-h-[44px] sm:min-h-0")}
            >
              {canLoadOlder ? "Load older" : "No older rows"}
            </Button>
          </div>
        </>
      )}
    </div>
  );
}

interface FilterSelectProps {
  label: string;
  value: string | null;
  options: string[];
  onChange: (v: string | null) => void;
}

function FilterSelect({ label, value, options, onChange }: FilterSelectProps) {
  return (
    <label className="flex items-center gap-1 text-xs text-muted-foreground">
      {label}
      <select
        value={value ?? ""}
        onChange={(e) => onChange(e.target.value || null)}
        className="h-9 rounded-md border border-input bg-transparent px-2 text-sm"
      >
        <option value="">All</option>
        {options.map((opt) => (
          <option key={opt} value={opt}>
            {opt}
          </option>
        ))}
      </select>
    </label>
  );
}
