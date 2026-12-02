/* Probes subsection — filters, cursor pagination, CSV export (T-503).
 *
 *  Mirrors the Queries page structure with probe-specific filters:
 *  kind pills (pre-existing enum), a model dropdown, a verdict dropdown,
 *  and a date range. Rows are ordered `ts DESC, id DESC` on the server
 *  (the schema column is `ts`, playing the role of `created_at` per
 *  the ticket). The `next_cursor` feeds the "Load older" button. */
"use client";

import { useCallback, useMemo, useState } from "react";

import { EmptyState } from "@/app/[locale]/(main)/agent/_components/empty-state";
import { ProbeTable } from "@/components/agent/ProbeTable";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { listProbes } from "@/lib/agent/api";
import type { ProbeDTO, ProbeKind } from "@/lib/agent/types";
import { cn } from "@/lib/utils";
import {
  useAgentProbeFacets,
  useAgentProbes,
} from "@/hooks/agent/useAgentProbes";

const PAGE_LIMIT = 50;
const CSV_MAX_PAGES = 2000;

const KINDS: ReadonlyArray<{ value: ProbeKind | null; label: string }> = [
  { value: null, label: "All" },
  { value: "extract_custom_html", label: "extract_custom_html" },
  { value: "classify_signal", label: "classify_signal" },
  { value: "relevance_gate", label: "relevance_gate" },
  { value: "boot_decomposition", label: "boot_decomposition" },
] as const;

interface DateRange {
  since: string | null;
  until: string | null;
}

function toCsv(rows: ProbeDTO[]): string {
  const header = [
    "ts",
    "kind",
    "input_hash",
    "token_cost",
    "duration_ms",
    "model_used",
    "verdict",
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
    const verdict =
      r.output && typeof r.output === "object" && "verdict" in r.output
        ? (r.output as Record<string, unknown>).verdict
        : "";
    lines.push(
      [
        r.ts,
        r.kind,
        r.input_hash,
        r.token_cost,
        r.duration_ms,
        r.model_used ?? "",
        verdict,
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
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

export default function AgentProbesPage() {
  const [kind, setKind] = useState<ProbeKind | null>(null);
  const [model, setModel] = useState<string | null>(null);
  const [verdict, setVerdict] = useState<string | null>(null);
  const [range, setRange] = useState<DateRange>({ since: null, until: null });
  const [olderPages, setOlderPages] = useState<ProbeDTO[][]>([]);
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
  } = useAgentProbes({
    kind,
    limit: PAGE_LIMIT,
    model,
    verdict_kind: verdict,
    since: range.since,
    until: range.until,
  });

  const facets = useAgentProbeFacets();

  const combined = useMemo<ProbeDTO[]>(
    () => [...(data?.items ?? []), ...olderPages.flat()],
    [data?.items, olderPages],
  );

  const totalTokens = useMemo(
    () => combined.reduce((sum, p) => sum + p.token_cost, 0),
    [combined],
  );

  const loadOlder = useCallback(async () => {
    const cursor =
      cursorStack.length === 0
        ? data?.next_cursor ?? null
        : cursorStack[cursorStack.length - 1];
    if (!cursor) return;
    const next = await listProbes({
      kind,
      limit: PAGE_LIMIT,
      cursor,
      model,
      verdict_kind: verdict,
      since: range.since,
      until: range.until,
    });
    setOlderPages((prev) => [...prev, next.items]);
    setCursorStack((prev) => [...prev, next.next_cursor ?? null]);
  }, [
    cursorStack,
    data?.next_cursor,
    kind,
    model,
    verdict,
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
      const all: ProbeDTO[] = [];
      let cursor: string | null | undefined = null;
      let pages = 0;
      do {
        const resp = await listProbes({
          kind,
          limit: PAGE_LIMIT,
          cursor,
          model,
          verdict_kind: verdict,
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
      downloadBlob(csv, `agent-probes-${stamp}.csv`, "text/csv");
    } finally {
      setExporting(false);
    }
  }, [kind, model, verdict, range.since, range.until]);

  const onFilterChange = useCallback(
    <T,>(setter: (v: T) => void) =>
      (next: T) => {
        resetPagination();
        setter(next);
      },
    [resetPagination],
  );

  const modelOptions = facets.data?.models ?? [];
  const verdictOptions = facets.data?.verdicts ?? [];

  return (
    <div className="grid gap-3">
      <div className="grid gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs uppercase tracking-wide text-muted-foreground">
            Kind
          </span>
          {KINDS.map((k) => {
            const active = kind === k.value;
            return (
              <button
                key={k.label}
                type="button"
                onClick={() => onFilterChange(setKind)(k.value)}
                className={cn(
                  "min-h-[44px] rounded-md border px-3 py-2 text-xs sm:min-h-0 sm:px-2.5 sm:py-1",
                  active
                    ? "border-foreground bg-foreground text-background"
                    : "border-border text-muted-foreground hover:text-foreground",
                )}
              >
                {k.label}
              </button>
            );
          })}
          <span className="flex w-full flex-wrap items-center gap-2 text-xs text-muted-foreground sm:ml-auto sm:w-auto sm:flex-nowrap">
            <Badge variant="outline">{data?.total ?? 0} total</Badge>
            <Badge variant="outline">
              {totalTokens.toLocaleString()} tokens (page)
            </Badge>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => refetch()}
              className="ml-auto min-h-[44px] sm:ml-0 sm:min-h-0"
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
          <FilterSelect
            label="Model"
            value={model}
            options={modelOptions}
            onChange={onFilterChange(setModel)}
          />
          <FilterSelect
            label="Verdict"
            value={verdict}
            options={verdictOptions}
            onChange={onFilterChange(setVerdict)}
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
          {(model || verdict || range.since || range.until) && (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => {
                setModel(null);
                setVerdict(null);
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
        <p className="text-xs text-muted-foreground">Loading probes…</p>
      ) : isError ? (
        <p className="text-xs text-destructive">Failed to load probes.</p>
      ) : combined.length === 0 ? (
        <EmptyState
          title="No probes yet."
          body="Not every run needs an LLM probe — many queries resolve using deterministic rules. Probes show up when a signal channel is unfamiliar or a page needs an extraction fallback."
          actionHref="/agent/controls"
          actionLabel="Open Controls"
        />
      ) : (
        <>
          <ProbeTable probes={combined} />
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
