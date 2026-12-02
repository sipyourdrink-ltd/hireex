/* Mobile column-card stack — the <md alternative to the ReactFlow canvas.
 *
 *  The VIZ-01 DAG has six columns (Signal Channels → Seed Queries →
 *  Companies → Extraction → Dedup → Job Postings) and renders comfortably
 *  at 1440px. Under 768px the 6-column layout overflows horizontally and
 *  node labels become unreadable. Per the mobile spec (Option A), we
 *  swap the ReactFlow canvas for a vertical stack of cards — one per
 *  pipeline column — and show a live particle-count per card so the
 *  operator still senses throughput. An "Open full DAG" trigger opens a
 *  fullscreen modal with the real ReactFlow for the moments when a
 *  detailed inspection is needed. */
"use client";

import { Maximize2 } from "lucide-react";
import { memo, type ReactElement } from "react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

import { toneCssVar } from "./palette";
import { NODE_SPECS } from "./topology";
import type {
  DagColumn,
  DagNodeCounts,
  DagNodeSpec,
  DagParticle,
  DagPulseState,
} from "./types";

const COLUMN_ORDER: readonly DagColumn[] = [
  "channels",
  "queries",
  "companies",
  "extraction",
  "dedup",
  "sinks",
] as const;

const COLUMN_LABEL: Record<DagColumn, string> = {
  channels: "Signals we watch",
  queries: "Searches we fire",
  companies: "Companies",
  extraction: "How we fetch jobs",
  dedup: "Duplicate filter",
  sinks: "Jobs",
};

function nodesByColumn(): Record<DagColumn, DagNodeSpec[]> {
  const empty: Record<DagColumn, DagNodeSpec[]> = {
    channels: [],
    queries: [],
    companies: [],
    extraction: [],
    dedup: [],
    sinks: [],
  };
  for (const spec of NODE_SPECS) {
    empty[spec.column].push(spec);
  }
  return empty;
}

export interface MobileDagStackProps {
  readonly counts: DagNodeCounts;
  readonly pulse: DagPulseState;
  readonly particles: DagParticle[];
  readonly connected: boolean;
  readonly inFlight: number;
  readonly onOpenFull: () => void;
}

/** Live particle counter — tallies particles whose source *or* target
 *  node belongs to the named column. Source-tally alone would under-
 *  count terminal columns (sinks), so we count either endpoint. */
function particlesForColumn(
  particles: DagParticle[],
  specsInColumn: DagNodeSpec[],
): number {
  if (particles.length === 0 || specsInColumn.length === 0) return 0;
  // ``Set<DagNodeId>.has(string)`` fails tsc strict; the edgeId split
  // yields arbitrary strings. Widen the set to ``Set<string>`` since
  // we only use it for membership testing, not for routing.
  const ids = new Set<string>(specsInColumn.map((s) => s.id));
  let total = 0;
  for (const p of particles) {
    const [from, to] = p.edgeId.split("->") as [string, string];
    if (ids.has(from) || ids.has(to)) total += p.batchCount;
  }
  return total;
}

function MobileDagStackInner({
  counts,
  pulse,
  particles,
  connected,
  inFlight,
  onOpenFull,
}: MobileDagStackProps): ReactElement {
  const grouped = nodesByColumn();
  const pulseSeconds = pulse.hz > 0 ? 1 / pulse.hz : 0;
  const animate =
    pulse.mode !== "paused" && !pulse.reducedMotion && !pulse.hidden;

  return (
    <div className="flex flex-col gap-3 rounded-md border border-border bg-card p-3">
      <header className="flex flex-wrap items-center gap-2 text-xs">
        <span className="inline-flex items-center gap-1 font-mono text-muted-foreground">
          <span
            className={cn(
              "size-2 rounded-full",
              connected ? "bg-emerald-500" : "bg-muted-foreground",
            )}
          />
          {connected ? "live" : "offline"}
        </span>
        <span className="font-mono text-muted-foreground">
          {inFlight}/20 in flight
        </span>
        <Button
          size="sm"
          variant="outline"
          onClick={onOpenFull}
          className="ml-auto h-11 px-3"
        >
          <Maximize2 className="size-3" />
          Open full DAG
        </Button>
      </header>

      <ol className="flex flex-col gap-2">
        {COLUMN_ORDER.map((col, idx) => {
          const specs = grouped[col];
          if (specs.length === 0) return null;
          const columnParticles = particlesForColumn(particles, specs);
          return (
            <li
              key={col}
              className="rounded-md border border-border bg-background/50 p-3"
            >
              <div className="flex items-center gap-2">
                <span className="font-mono text-[10px] tabular-nums text-muted-foreground">
                  {String(idx + 1).padStart(2, "0")}
                </span>
                <h3 className="flex-1 text-sm font-medium text-foreground">
                  {COLUMN_LABEL[col]}
                </h3>
                <span
                  className="shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground"
                  aria-label={`${columnParticles} particles in flight`}
                >
                  {columnParticles > 0 ? `${columnParticles} live` : "idle"}
                </span>
              </div>
              <ul className="mt-2 flex flex-col gap-1.5">
                {specs.map((spec) => {
                  const dot = toneCssVar(spec.tone);
                  const count = counts[spec.id];
                  return (
                    <li
                      key={spec.id}
                      className="flex items-center gap-2 rounded-md bg-card px-2 py-1.5"
                    >
                      <span
                        aria-hidden
                        className={cn(
                          "inline-block size-2 shrink-0 rounded-full",
                          animate ? "dag-node-dot" : undefined,
                        )}
                        style={{
                          backgroundColor:
                            pulse.mode === "paused"
                              ? "var(--tier-skip)"
                              : dot,
                          ["--dag-pulse-duration" as string]:
                            `${pulseSeconds}s`,
                        }}
                      />
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-xs font-medium text-foreground">
                          {spec.label}
                        </div>
                        {spec.sublabel ? (
                          <div className="truncate font-mono text-[10px] text-muted-foreground">
                            {spec.sublabel}
                          </div>
                        ) : null}
                      </div>
                      {typeof count === "number" ? (
                        <span className="shrink-0 font-mono text-[11px] tabular-nums text-foreground">
                          {count.toLocaleString()}
                        </span>
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

export const MobileDagStack = memo(MobileDagStackInner);
