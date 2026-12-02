/* Generic bucket node used for seed queries, companies, extraction and
 *  dedup columns. Displays a label, optional sublabel, an optional
 *  live counter and a tone-coloured pulse dot. */
"use client";

import { memo } from "react";
import { Handle, Position } from "@xyflow/react";

import { cn } from "@/lib/utils";

import { toneCssVar } from "../palette";
import type { DagNodeSpec, DagPulseState } from "../types";

export interface BucketNodeData {
  readonly spec: DagNodeSpec;
  readonly pulse: DagPulseState;
  readonly count?: number;
  readonly dimmed: boolean;
  readonly focused: boolean;
}

function BucketNodeInner({ data }: { data: BucketNodeData }) {
  const { spec, pulse, count, dimmed, focused } = data;
  const dot = toneCssVar(spec.tone);
  const pulseSeconds = pulse.hz > 0 ? 1 / pulse.hz : 0;
  return (
    <div
      className={cn(
        // See channel-node for the contrast rationale — bg flipped from
        // `bg-card` (the canvas ground) to `bg-background` so the node
        // reads as a distinct surface in both oat-milk modes.
        "rounded-md border-2 border-muted-foreground/30 bg-background px-3 py-2 shadow-sm transition-opacity",
        spec.deepLink ? "cursor-pointer" : undefined,
        focused ? "ring-1 ring-[var(--ring)]" : undefined,
        dimmed ? "opacity-40" : "opacity-100",
      )}
      style={{ width: 172 }}
    >
      <Handle
        type="target"
        position={Position.Left}
        className="!size-1 !border-0 !bg-transparent"
      />
      <div className="flex items-start gap-2">
        <span
          aria-hidden
          className={cn(
            "mt-1 inline-block size-2 shrink-0 rounded-full",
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
      </div>
      <Handle
        type="source"
        position={Position.Right}
        className="!size-1 !border-0 !bg-transparent"
      />
    </div>
  );
}

export const BucketNode = memo(BucketNodeInner);
