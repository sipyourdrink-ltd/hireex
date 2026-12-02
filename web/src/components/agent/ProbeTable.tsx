/* `agent_probes` table.
 *
 *  Click a row to expand its input/output JSON. JSON is rendered with
 *  a plain `<pre>` (no Monaco) — probe payloads are small and frequent,
 *  so any heavyweight viewer would defeat the dense-overview goal of
 *  this tab.
 *
 *  Mobile (<sm): the table becomes a stacked-card list — each card
 *  shows kind/input hash on top and a collapsible input/output block.
 *  ≥sm the standard wide table renders inside `overflow-x-auto` as
 *  before. */
"use client";

import { ChevronDown, ChevronRight } from "lucide-react";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import type { ProbeDTO } from "@/lib/agent/types";

function formatTs(ts: string): string {
  try {
    return new Date(ts).toLocaleString();
  } catch {
    return ts;
  }
}

function pretty(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export interface ProbeTableProps {
  probes: ProbeDTO[];
}

export function ProbeTable({ probes }: ProbeTableProps) {
  if (probes.length === 0) {
    return (
      <div className="rounded-md border border-dashed border-border p-6 text-center text-sm text-muted-foreground">
        No probes recorded yet.
      </div>
    );
  }
  return (
    <>
      {/* Mobile: stacked-card list. */}
      <ul className="grid gap-2 sm:hidden">
        {probes.map((p, idx) => (
          <ProbeCard key={p.uuid ?? p.id ?? `${p.input_hash}-${idx}`} probe={p} />
        ))}
      </ul>

      {/* ≥sm: the dense table. */}
      <div className="hidden overflow-x-auto rounded-md border border-border sm:block">
        <table className="w-full text-xs">
          <thead className="bg-muted/40 text-left text-[10px] uppercase tracking-wide text-muted-foreground">
            <tr>
              <th className="px-3 py-2" />
              <th className="px-3 py-2">Kind</th>
              <th className="px-3 py-2">Input hash</th>
              <th className="px-3 py-2">Tokens</th>
              <th className="px-3 py-2">Duration</th>
              <th className="px-3 py-2">Model</th>
              <th className="px-3 py-2">When</th>
            </tr>
          </thead>
          <tbody>
            {probes.map((p, idx) => (
              <ProbeRow key={p.uuid ?? p.id ?? `${p.input_hash}-${idx}`} probe={p} />
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function ProbeRow({ probe }: { probe: ProbeDTO }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <tr
        className="cursor-pointer border-t border-border/60 hover:bg-muted/30"
        onClick={() => setOpen((v) => !v)}
      >
        <td className="px-2 py-2 align-middle">
          {open ? (
            <ChevronDown className="size-3 text-muted-foreground" />
          ) : (
            <ChevronRight className="size-3 text-muted-foreground" />
          )}
        </td>
        <td className="px-3 py-2">
          <Badge variant="outline">{probe.kind}</Badge>
        </td>
        <td className="px-3 py-2 font-mono text-[10px]">
          {probe.input_hash.slice(0, 8)}
        </td>
        <td className="px-3 py-2 tabular-nums">{probe.token_cost}</td>
        <td className="px-3 py-2 tabular-nums">{probe.duration_ms} ms</td>
        <td className="px-3 py-2 text-muted-foreground">
          {probe.model_used ?? "—"}
        </td>
        <td className="px-3 py-2 text-muted-foreground">
          {formatTs(probe.ts)}
        </td>
      </tr>
      {open && (
        <tr className="border-t border-border/60 bg-muted/20">
          <td colSpan={7} className="px-3 py-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <div className="mb-1 text-[10px] uppercase tracking-wide text-muted-foreground">
                  Input
                </div>
                <pre className="max-h-64 overflow-auto rounded-md bg-background p-2 font-mono text-[11px] leading-snug">
                  {probe.input != null ? pretty(probe.input) : "—"}
                </pre>
              </div>
              <div>
                <div className="mb-1 text-[10px] uppercase tracking-wide text-muted-foreground">
                  Output
                </div>
                <pre className="max-h-64 overflow-auto rounded-md bg-background p-2 font-mono text-[11px] leading-snug">
                  {pretty(probe.output)}
                </pre>
              </div>
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

/** Mobile twin of ProbeRow — one card, same disclosure semantics. */
function ProbeCard({ probe }: { probe: ProbeDTO }) {
  const [open, setOpen] = useState(false);
  return (
    <li className="rounded-md border border-border bg-card">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="flex w-full min-h-[44px] items-center gap-2 px-3 py-2 text-left"
      >
        {open ? (
          <ChevronDown className="size-4 shrink-0 text-muted-foreground" />
        ) : (
          <ChevronRight className="size-4 shrink-0 text-muted-foreground" />
        )}
        <Badge variant="outline" className="shrink-0">
          {probe.kind}
        </Badge>
        <span className="font-mono text-[11px] text-muted-foreground">
          {probe.input_hash.slice(0, 8)}
        </span>
        <span className="ml-auto shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground">
          {probe.token_cost} tok
        </span>
      </button>
      <div className="flex flex-wrap gap-x-4 gap-y-1 border-t border-border/60 px-3 py-2 text-[11px] text-muted-foreground">
        <span>{probe.duration_ms} ms</span>
        <span>{probe.model_used ?? "—"}</span>
        <span className="ml-auto">{formatTs(probe.ts)}</span>
      </div>
      {open && (
        <div className="grid gap-3 border-t border-border/60 px-3 py-2">
          <div>
            <div className="mb-1 text-[10px] uppercase tracking-wide text-muted-foreground">
              Input
            </div>
            <pre className="max-h-48 overflow-auto rounded-md bg-background p-2 font-mono text-[11px] leading-snug">
              {probe.input != null ? pretty(probe.input) : "—"}
            </pre>
          </div>
          <div>
            <div className="mb-1 text-[10px] uppercase tracking-wide text-muted-foreground">
              Output
            </div>
            <pre className="max-h-48 overflow-auto rounded-md bg-background p-2 font-mono text-[11px] leading-snug">
              {pretty(probe.output)}
            </pre>
          </div>
        </div>
      )}
    </li>
  );
}
