/* Sink node — right-anchored card for `agent_job_postings` and
 *  `job_listings` totals. Uses the `applied` (olive) tone so completed-
 *  output reads as positive regardless of pulse state. */
"use client";

import { memo } from "react";
import { Handle, Position } from "@xyflow/react";

import { cn } from "@/lib/utils";

import { toneCssVar } from "../palette";
import type { DagNodeSpec, DagPulseState } from "../types";

export interface SinkNodeData {
  readonly spec: DagNodeSpec;
  readonly pulse: DagPulseState;
  readonly count?: number;
  readonly dimmed: boolean;
  readonly focused: boolean;
}

function SinkNodeInner({ data }: { data: SinkNodeData }) {
  const { spec, pulse, count, dimmed, focused } = data;
  const dot = toneCssVar(spec.tone);
  const pulseSeconds = pulse.hz > 0 ? 1 / pulse.hz : 0;
  return (
    <div
      className={cn(
        // Sink nodes keep their olive accent border — but bumped to 2px
        // and flipped to `bg-background` so they're visually distinct
        // from the `bg-card` canvas like the other node kinds.
        "flex items-center gap-2 rounded-md border-2 border-[var(--tier-applied)]/60 bg-background px-3 py-2 shadow-sm transition-opacity",
        spec.deepLink ? "cursor-pointer" : undefined,
        focused ? "ring-1 ring-[var(--ring)]" : undefined,
        dimmed ? "opacity-40" : "opacity-100",
      )}
      style={{ width: 188 }}
    >
      <Handle
        type="target"
        position={Position.Left}
        className="!size-1 !border-0 !bg-transparent"
      />
      <span
        aria-hidden
        className={cn(
          "inline-block size-2 shrink-0 rounded-full",
          pulse.mode !== "paused" && !pulse.reducedMotion && !pulse.hidden
            ? "dag-node-dot"
            : undefined,
        )}
        style={{
          backgroundColor: pulse.mode === "paused" ? "var(--tier-skip)" : dot,
          ["--dag-pulse-duration" as string]: `${pulseSeconds}s`,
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
      <Handle
        type="source"
        position={Position.Right}
        className="!size-1 !border-0 !bg-transparent"
      />
    </div>
  );
}

export const SinkNode = memo(SinkNodeInner);
