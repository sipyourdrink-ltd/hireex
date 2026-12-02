/* ReactFlow custom edge that hosts the animated particles.
 *
 *  The underlying path is the standard bezier `BaseEdge` — cheap,
 *  accessible, well-styled by the @xyflow/react base CSS. On top of it
 *  we overlay zero-or-more `<Particle>` elements keyed by particle id;
 *  each grabs a ref to the SVG path and animates along it with framer-
 *  motion. We read particles for this edge from a React context
 *  supplied by `<DiscoveryDag>`. */
"use client";

import {
  BaseEdge,
  EdgeLabelRenderer,
  getBezierPath,
  type EdgeProps,
} from "@xyflow/react";
import { memo, useContext, useEffect, useRef, useState } from "react";

import { Particle } from "./particle";
import { DagContext } from "../discovery-dag-context";

function FlowingEdgeInner(props: EdgeProps) {
  const {
    id,
    sourceX,
    sourceY,
    targetX,
    targetY,
    sourcePosition,
    targetPosition,
    markerEnd,
    style,
    data,
  } = props;

  const [edgePath] = getBezierPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
  });

  const ctx = useContext(DagContext);
  const particles = ctx?.particlesByEdge.get(id) ?? [];
  const pathRef = useRef<SVGPathElement | null>(null);
  const [node, setNode] = useState<SVGPathElement | null>(null);

  useEffect(() => {
    setNode(pathRef.current);
  }, []);

  // `data.dimmed` is a boolean flag we inject from the parent so the
  // hover-dim state can reach down here through ReactFlow's edge-data
  // channel instead of a separate context hop.
  const dimmed = (data as { dimmed?: boolean } | undefined)?.dimmed === true;

  return (
    <>
      <BaseEdge
        id={id}
        path={edgePath}
        markerEnd={markerEnd}
        // `var(--border)` collapses to ~6% lightness delta on the dark
        // oat-milk preset and the dashed stroke disappears entirely.
        // Switching to `--muted-foreground` + 1.5px keeps the edge
        // legible on cream AND espresso grounds.
        style={{
          stroke: "var(--muted-foreground)",
          strokeWidth: 1.5,
          strokeDasharray: "4 4",
          opacity: dimmed ? 0.2 : 0.55,
          ...style,
        }}
      />
      {/* Duplicate invisible path whose ref we expose to the particle so
          it can sample `getPointAtLength`. Keeping it off the visible
          stroke lets us animate without re-rendering the base edge. */}
      <path
        ref={pathRef}
        d={edgePath}
        fill="none"
        stroke="none"
        pointerEvents="none"
      />
      <EdgeLabelRenderer>
        {particles.length > 0 ? (
          <svg
            className="pointer-events-none absolute left-0 top-0"
            style={{
              width: 0,
              height: 0,
              overflow: "visible",
            }}
          />
        ) : null}
      </EdgeLabelRenderer>
      {particles.map((p) => (
        <Particle
          key={p.id}
          particle={p}
          path={node}
          reducedMotion={ctx?.pulse.reducedMotion ?? false}
          hidden={ctx?.pulse.hidden ?? false}
          paused={ctx?.pulse.mode === "paused"}
        />
      ))}
    </>
  );
}

export const FlowingEdge = memo(FlowingEdgeInner);
