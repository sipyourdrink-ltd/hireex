/* `agent_queries` table.
 *
 *  Each row shows text, intent, channel, fired-at, yield count, and
 *  cost-decay. The yield column carries an inline sparkline-style bar
 *  to make the relative magnitude pop in dense tables.
 *
 *  Mobile (<sm): the table becomes a stacked card list — one card per
 *  query, labels paired with values so nothing gets cropped. ≥sm the
 *  standard dense table renders inside an `overflow-x-auto` wrapper as
 *  before. */
"use client";

import { useMemo } from "react";

import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import type { QueryDTO } from "@/lib/agent/types";

function formatTs(ts: string | null | undefined): string {
  if (!ts) return "never";
  try {
    return new Date(ts).toLocaleString();
  } catch {
    return ts;
  }
}

export interface QueryTableProps {
  queries: QueryDTO[];
}

export function QueryTable({ queries }: QueryTableProps) {
  const maxYield = useMemo(
    () =>
      queries.reduce(
        (m, q) => (q.yield_count > m ? q.yield_count : m),
        1,
      ),
    [queries],
  );

  if (queries.length === 0) {
    return (
      <div className="rounded-md border border-dashed border-border p-6 text-center text-sm text-muted-foreground">
        No queries fired yet.
      </div>
    );
  }

  return (
    <>
      {/* Mobile: stacked-card list. */}
      <ul className="grid gap-2 sm:hidden">
        {queries.map((q, idx) => (
          <li
            key={q.uuid ?? q.id ?? `${q.text}-${idx}`}
            className="rounded-md border border-border bg-card p-3"
          >
            <div className="mb-2 flex items-center gap-2">
              <Badge variant="outline" className="capitalize">
                {q.intent}
              </Badge>
              <span className="font-mono text-[11px] lowercase text-muted-foreground">
                {q.channel}
              </span>
              <span className="ml-auto text-[11px] text-muted-foreground">
                {formatTs(q.fired_ts)}
              </span>
            </div>
            <p className="mb-2 break-words font-mono text-xs text-foreground">
              {q.text}
            </p>
            <div className="flex items-center gap-3 text-[11px] text-muted-foreground">
              <div className="flex-1">
                <div className="mb-0.5 text-[10px] uppercase tracking-wide">
                  Yield
                </div>
                <YieldSparkline value={q.yield_count} max={maxYield} />
              </div>
              <div className="shrink-0">
                <div className="mb-0.5 text-[10px] uppercase tracking-wide">
                  Cost decay
                </div>
                <span className="font-mono tabular-nums">
                  {q.cost_decay.toFixed(2)}
                </span>
              </div>
            </div>
          </li>
        ))}
      </ul>

      {/* ≥sm: the dense table. */}
      <div className="hidden overflow-x-auto rounded-md border border-border sm:block">
        <table className="w-full text-xs">
          <thead className="bg-muted/40 text-left text-[10px] uppercase tracking-wide text-muted-foreground">
            <tr>
              <th className="px-3 py-2">Text</th>
              <th className="px-3 py-2">Intent</th>
              <th className="px-3 py-2">Channel</th>
              <th className="px-3 py-2">Fired</th>
              <th className="px-3 py-2">Yield</th>
              <th className="px-3 py-2">Cost decay</th>
            </tr>
          </thead>
          <tbody>
            {queries.map((q, idx) => (
              <tr
                key={q.uuid ?? q.id ?? `${q.text}-${idx}`}
                className="border-t border-border/60 hover:bg-muted/30"
              >
                <td className="max-w-[24rem] truncate px-3 py-2 font-mono">
                  {q.text}
                </td>
                <td className="px-3 py-2">
                  <Badge variant="outline" className="capitalize">
                    {q.intent}
                  </Badge>
                </td>
                <td className="px-3 py-2 font-mono lowercase">{q.channel}</td>
                <td className="px-3 py-2 text-muted-foreground">
                  {formatTs(q.fired_ts)}
                </td>
                <td className="px-3 py-2">
                  <YieldSparkline value={q.yield_count} max={maxYield} />
                </td>
                <td className="px-3 py-2 text-muted-foreground">
                  {q.cost_decay.toFixed(2)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function YieldSparkline({ value, max }: { value: number; max: number }) {
  const ratio = max > 0 ? Math.min(1, value / max) : 0;
  const width = `${Math.round(ratio * 100)}%`;
  return (
    <div className="flex w-full min-w-[6rem] items-center gap-2 sm:w-32">
      <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-muted">
        <div
          className={cn(
            "h-full",
            ratio > 0.66
              ? "bg-emerald-500"
              : ratio > 0.33
                ? "bg-amber-500"
                : "bg-muted-foreground/50",
          )}
          style={{ width }}
        />
      </div>
      <span className="tabular-nums text-foreground">{value}</span>
    </div>
  );
}
