/* Signal-channel card node.
 *
 *  Thin, left-anchored pill that lives in the left-most DAG column. The
 *  coloured dot uses the `next` tier token (terracotta in oat-milk) so
 *  particles arriving from the channel read as "recent / next up". */
"use client";

import { memo } from "react";
import { Handle, Position } from "@xyflow/react";

import { cn } from "@/lib/utils";

import { toneCssVar } from "../palette";
import type { DagNodeSpec, DagPulseState } from "../types";

export interface ChannelNodeData {
  readonly spec: DagNodeSpec;
  readonly pulse: DagPulseState;
  readonly dimmed: boolean;
  readonly focused: boolean;
}

function ChannelNodeInner({ data }: { data: ChannelNodeData }) {
  const { spec, pulse, dimmed, focused } = data;
  const dot = toneCssVar(spec.tone);
  const pulseSeconds = pulse.hz > 0 ? 1 / pulse.hz : 0;

  return (
    <div
      className={cn(
        // Container is `bg-card`; nodes use `bg-background` so the two
        // surfaces differ by ~4% lightness instead of being identical.
        // `border-2` + `muted-foreground/30` gives the outline enough
        // contrast to be readable on both cream + espresso grounds.
        "flex items-center gap-2 rounded-md border-2 border-muted-foreground/30 bg-background px-3 py-2 shadow-sm transition-opacity",
        spec.deepLink ? "cursor-pointer" : undefined,
        focused ? "ring-1 ring-[var(--ring)]" : undefined,
        dimmed ? "opacity-40" : "opacity-100",
      )}
      style={{ width: 172 }}
    >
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
      <Handle
        type="source"
        position={Position.Right}
        className="!size-1 !border-0 !bg-transparent"
      />
    </div>
  );
}

export const ChannelNode = memo(ChannelNodeInner);
