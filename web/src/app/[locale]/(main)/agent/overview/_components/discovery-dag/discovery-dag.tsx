/* Discovery DAG — the "live particle flow" viz for /agent/overview.
 *
 *  High-level wiring:
 *    - `useAuditStream` keeps a normalised DagEvent ring buffer.
 *    - `useAgentTopology` derives pulse + count state from /agent/status.
 *    - `useParticleQueue` turns fresh events into ≤40 animated particles
 *      (or ≤20 under sm — cuts GPU on battery-powered devices).
 *    - A ReactFlow canvas renders nodes/edges from `topology.ts` with
 *      custom components that read pulse + dimming state through
 *      `DagContext`.
 *    - Hovering a node dims every other node (40% opacity) and opens a
 *      side panel with the last 30 matching events. Under sm the side
 *      panel becomes a bottom sheet (not absolute-positioned).
 *    - Clicking a node follows its deep link.
 *    - `visibilitychange` + `prefers-reduced-motion` are honoured for
 *      the tab-hidden 0% CPU and accessibility contracts.
 *
 *  Mobile:
 *    - Under md (768px) we swap the ReactFlow canvas for a vertical
 *      `MobileDagStack` — one card per pipeline column with a live
 *      particle counter. A "Open full DAG" button opens a fullscreen
 *      dialog with the real ReactFlow, particle budget trimmed to 20
 *      and node labels hidden under xs. */
"use client";

// Base react-flow stylesheet is imported from `src/app/globals.css` — see
// the comment there. Importing it here as a module side effect was dropped
// by Next 16 / Turbopack prod builds, which left every node + edge invisible.
import {
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  Panel,
  ReactFlow,
  ReactFlowProvider,
  type Edge,
  type Node,
  type NodeTypes,
  type EdgeTypes,
} from "@xyflow/react";
import { X } from "lucide-react";
import { useRouter } from "next/navigation";
import { useTheme } from "next-themes";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactElement,
} from "react";

import { Button } from "@/components/ui/button";
import { useBreakpoint } from "@/hooks/use-media-query";
import { cn } from "@/lib/utils";

import { DagContext, type DagContextValue } from "./discovery-dag-context";
import { FlowingEdge } from "./edges/flowing-edge";
import { useAgentTopology } from "./hooks/use-agent-topology";
import { useAuditStream } from "./hooks/use-audit-stream";
import { useParticleQueue } from "./hooks/use-particle-queue";
import { MobileDagStack } from "./mobile-dag-stack";
import { BucketNode } from "./nodes/bucket-node";
import { ChannelNode } from "./nodes/channel-node";
import { SinkNode } from "./nodes/sink-node";
import { EDGE_SPECS, NODE_SPECS, nodeById, nodePositions } from "./topology";
import type {
  DagEvent,
  DagNodeId,
  DagParticle,
  DagPulseState,
} from "./types";

const NODE_TYPES: NodeTypes = {
  channel: ChannelNode,
  bucket: BucketNode,
  sink: SinkNode,
};

const EDGE_TYPES: EdgeTypes = {
  flowing: FlowingEdge,
};

const DESKTOP_BUDGET = 40;
const MOBILE_BUDGET = 20;

/** Small CSS injection — the pulse keyframe for node dots. Declaring
 *  once here keeps the node components shader-free; the animation
 *  duration is parameterised per-node via `--dag-pulse-duration`. Also
 *  hides node labels under xs when ReactFlow runs in the fullscreen
 *  modal on a very narrow device (the `.dag-compact` class is set on
 *  the ReactFlow wrapper). */
const PULSE_CSS = `
  @keyframes dag-node-dot-pulse {
    0%, 100% { box-shadow: 0 0 0 0 currentColor; transform: scale(1); }
    50%      { box-shadow: 0 0 0 4px transparent; transform: scale(1.25); }
  }
  .dag-node-dot {
    animation: dag-node-dot-pulse var(--dag-pulse-duration, 2s) ease-in-out infinite;
  }
  @media (prefers-reduced-motion: reduce) {
    .dag-node-dot { animation: none; }
  }
  @keyframes dag-flash {
    0%   { box-shadow: inset 0 0 0 2px var(--destructive); }
    100% { box-shadow: inset 0 0 0 0 transparent; }
  }
  .dag-flash { animation: dag-flash 200ms ease-out 1; }
  @media (max-width: 480px) {
    .dag-compact .react-flow__node :where(.dag-node-label, div > div) { display: none; }
    .dag-compact .react-flow__node .dag-node-dot { margin: 0; }
  }
`;

export function DiscoveryDag(): ReactElement {
  return (
    <ReactFlowProvider>
      <DiscoveryDagInner />
    </ReactFlowProvider>
  );
}

function DiscoveryDagInner(): ReactElement {
  const router = useRouter();
  const reducedMotion = usePrefersReducedMotion();
  const hidden = useTabHidden();
  // Tailwind md = 768px. Under 768 we use the mobile stack layout.
  const isMdUp = useBreakpoint("md");
  const isMobile = !isMdUp;
  // Force xyflow's internal `.react-flow.{light|dark}` wrapper class to
  // match the app theme — otherwise the default `light` class overrides
  // our dark-preset `--xy-*` tokens and the canvas bg + controls bleed
  // into the oat-milk ground, which manifested as "empty rectangle".
  // `resolvedTheme` is "light" | "dark" once mounted; pre-mount we fall
  // back to `system` so xyflow handles the prefers-color-scheme probe.
  const { resolvedTheme } = useTheme();
  const colorMode: "light" | "dark" | "system" =
    resolvedTheme === "dark" || resolvedTheme === "light"
      ? resolvedTheme
      : "system";

  const [fullscreen, setFullscreen] = useState(false);
  // When the user opens the fullscreen modal we still want the
  // mobile-budget to apply — the device is the same, the canvas is just
  // maximised. `useFullBudget` flips to the desktop budget only when
  // we're natively rendering on a ≥md viewport.
  const useFullBudget = isMdUp;

  const { events, connected, lastDestructiveAt } = useAuditStream();
  const { counts, pulse: basePulse, paused } = useAgentTopology(
    reducedMotion,
    hidden,
  );
  const pulse: DagPulseState = useMemo(
    () => ({ ...basePulse, reducedMotion, hidden }),
    [basePulse, reducedMotion, hidden],
  );
  const budget = useFullBudget ? DESKTOP_BUDGET : MOBILE_BUDGET;
  const particleLifetimeFactor = useFullBudget ? 1 : 1.8 / 2.4; // 1.8s target from 2.4s baseline
  const { particles, inFlight } = useParticleQueue(events, paused, hidden, {
    budget,
    lifetimeFactor: particleLifetimeFactor,
  });

  const [hoveredNode, setHoveredNode] = useState<DagNodeId | null>(null);
  const [flashing, setFlashing] = useState<boolean>(false);
  const flashTimer = useRef<number | null>(null);

  // Flash the canvas border when the agent reports it has exhausted
  // every extraction tier — see VIZ-01 spec, 200ms destructive pulse.
  useEffect(() => {
    if (!lastDestructiveAt) return;
    setFlashing(true);
    if (flashTimer.current != null) window.clearTimeout(flashTimer.current);
    flashTimer.current = window.setTimeout(() => setFlashing(false), 220);
    return () => {
      if (flashTimer.current != null) window.clearTimeout(flashTimer.current);
    };
  }, [lastDestructiveAt]);

  // If the viewport grows past md while the fullscreen modal is open,
  // close it — the inline canvas is already visible and the modal is
  // now redundant.
  useEffect(() => {
    if (isMdUp && fullscreen) setFullscreen(false);
  }, [isMdUp, fullscreen]);

  const particlesByEdge = useMemo(() => {
    const map = new Map<string, DagParticle[]>();
    for (const p of particles) {
      const bucket = map.get(p.edgeId) ?? [];
      bucket.push(p);
      map.set(p.edgeId, bucket);
    }
    return map;
  }, [particles]);

  const contextValue: DagContextValue = useMemo(
    () => ({ particlesByEdge, pulse }),
    [particlesByEdge, pulse],
  );

  const nodes = useMemo<Node[]>(() => {
    const positions = nodePositions();
    return NODE_SPECS.map<Node>((spec) => {
      const pos = positions.get(spec.id) ?? { x: 0, y: 0 };
      const dimmed = hoveredNode !== null && hoveredNode !== spec.id;
      const focused = hoveredNode === spec.id;
      return {
        id: spec.id,
        type: spec.kind,
        position: pos,
        data: {
          spec,
          pulse,
          count: counts[spec.id],
          dimmed,
          focused,
        },
        connectable: false,
        selectable: false,
        draggable: false,
      };
    });
  }, [counts, hoveredNode, pulse]);

  const edges = useMemo<Edge[]>(() => {
    return EDGE_SPECS.map<Edge>((spec) => {
      const dimmed =
        hoveredNode !== null &&
        hoveredNode !== spec.source &&
        hoveredNode !== spec.target;
      return {
        id: spec.id,
        type: "flowing",
        source: spec.source,
        target: spec.target,
        data: { dimmed },
      };
    });
  }, [hoveredNode]);

  const onNodeMouseEnter = useCallback((_: unknown, node: Node): void => {
    setHoveredNode(node.id as DagNodeId);
  }, []);
  const onNodeMouseLeave = useCallback((): void => {
    setHoveredNode(null);
  }, []);
  const onNodeClick = useCallback(
    (_: unknown, node: Node): void => {
      const spec = nodeById(node.id as DagNodeId);
      if (spec?.deepLink) router.push(spec.deepLink);
    },
    [router],
  );

  const hoveredSpec = hoveredNode ? nodeById(hoveredNode) : undefined;
  const hoveredEvents = useMemo<DagEvent[]>(() => {
    if (!hoveredNode) return [];
    const matches = events.filter(
      (e) => e.from === hoveredNode || e.to === hoveredNode,
    );
    return matches.slice(-30).reverse();
  }, [events, hoveredNode]);

  // Shared canvas JSX reused by the inline (≥md) and fullscreen (<md)
  // render paths. `compactLabels` hides text under xs via the
  // `.dag-compact` class defined in PULSE_CSS.
  const renderCanvas = (compactLabels: boolean): ReactElement => (
    <div
      className={cn(
        "relative w-full overflow-hidden rounded-md border border-border bg-card",
        compactLabels ? "dag-compact" : undefined,
        flashing ? "dag-flash" : undefined,
      )}
      // Safari collapses `h-full` to 0 inside some flex-1 columns, which
      // leaves the ReactFlow viewport at zero height — the empty rectangle
      // bug. A flex basis + min-height keeps the canvas tall on all engines
      // while still letting the parent flex column grow it.
      style={{ flex: "1 1 560px", minHeight: 560 }}
    >
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={NODE_TYPES}
        edgeTypes={EDGE_TYPES}
        colorMode={colorMode}
        fitView
        fitViewOptions={{ padding: 0.15, minZoom: 0.4, maxZoom: 1.5 }}
        minZoom={0.4}
        maxZoom={2.0}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        zoomOnDoubleClick={false}
        proOptions={{ hideAttribution: true }}
        onNodeMouseEnter={onNodeMouseEnter}
        onNodeMouseLeave={onNodeMouseLeave}
        onNodeClick={onNodeClick}
      >
        <Background
          variant={BackgroundVariant.Dots}
          gap={24}
          size={1.4}
          // `--border` sits only 6% lightness above `--card` in dark oat-
          // milk — the dot grid was invisible. `--muted-foreground` has
          // enough contrast in both modes without overpowering the nodes.
          color="var(--muted-foreground)"
          style={{ opacity: 0.35 }}
        />
        <Controls showInteractive={false} position="bottom-right" />
        <MiniMap
          pannable
          zoomable
          nodeStrokeWidth={2}
          position="top-right"
          style={{
            height: 80,
            width: 140,
            background: "var(--card)",
            border: "1px solid var(--border)",
            borderRadius: 6,
          }}
        />
        <Panel
          position="top-left"
          className="rounded-md border border-border bg-card px-2 py-1 text-[11px] text-muted-foreground"
        >
          <span className="mr-2 inline-flex items-center gap-1 font-mono">
            <span
              className={cn(
                "size-2 rounded-full",
                connected ? "bg-emerald-500" : "bg-muted-foreground",
              )}
            />
            {connected ? "live" : "offline"}
          </span>
          <span className="font-mono">
            {inFlight}/{budget}
          </span>
        </Panel>
      </ReactFlow>

      {hoveredNode && hoveredSpec ? (
        <aside
          className={cn(
            "pointer-events-none absolute z-10 rounded-md border border-border bg-card/95 p-3 text-xs shadow-lg backdrop-blur-sm",
            // Desktop: floating side panel. <sm: stuck to the bottom
            // of the canvas as a sheet-style strip.
            "right-4 top-4 w-64",
            "max-sm:inset-x-2 max-sm:bottom-2 max-sm:right-auto max-sm:top-auto max-sm:w-auto",
          )}
          aria-label={`Recent events for ${hoveredSpec.label}`}
        >
          <header className="mb-2 flex items-center justify-between">
            <span className="font-medium text-foreground">
              {hoveredSpec.label}
            </span>
            <span className="font-mono text-[10px] text-muted-foreground">
              {hoveredEvents.length} events
            </span>
          </header>
          {hoveredEvents.length === 0 ? (
            <p className="text-muted-foreground">No recent audit events.</p>
          ) : (
            <ul className="grid max-h-64 gap-0.5 overflow-y-auto font-mono text-[10px]">
              {hoveredEvents.map((e) => (
                <li key={e.id} className="flex gap-2">
                  <span className="shrink-0 text-muted-foreground">
                    {formatTs(e.ts)}
                  </span>
                  <span className="truncate">{e.event}</span>
                </li>
              ))}
            </ul>
          )}
        </aside>
      ) : null}
    </div>
  );

  return (
    <DagContext.Provider value={contextValue}>
      <style dangerouslySetInnerHTML={{ __html: PULSE_CSS }} />
      {isMobile ? (
        <MobileDagStack
          counts={counts}
          pulse={pulse}
          particles={particles}
          connected={connected}
          inFlight={inFlight}
          onOpenFull={() => setFullscreen(true)}
        />
      ) : (
        renderCanvas(false)
      )}

      {fullscreen && isMobile ? (
        <div
          className="fixed inset-0 z-50 flex flex-col gap-2 bg-background p-2"
          role="dialog"
          aria-modal="true"
          aria-label="Discovery pipeline — full DAG"
        >
          <header className="flex items-center gap-2">
            <span className="text-sm font-medium text-foreground">
              Discovery pipeline
            </span>
            <span className="text-[11px] text-muted-foreground">
              rotate for landscape
            </span>
            <Button
              size="sm"
              variant="outline"
              onClick={() => setFullscreen(false)}
              className="ml-auto h-10 w-10 p-0"
              aria-label="Close full DAG"
            >
              <X className="size-4" />
            </Button>
          </header>
          <div className="flex-1">{renderCanvas(true)}</div>
        </div>
      ) : null}
    </DagContext.Provider>
  );
}

function formatTs(ts: string | null): string {
  if (!ts) return "";
  try {
    return new Date(ts).toLocaleTimeString();
  } catch {
    return ts;
  }
}

/** Tracks `prefers-reduced-motion` via `matchMedia`. Updated live when
 *  the user flips the OS accessibility setting during a session. */
function usePrefersReducedMotion(): boolean {
  const [reduced, setReduced] = useState<boolean>(() => {
    if (typeof window === "undefined") return false;
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  });
  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const onChange = (e: MediaQueryListEvent): void => setReduced(e.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);
  return reduced;
}

/** True while `document.visibilityState` is `hidden`. Used to gate
 *  particle emission + rAF loops to hit the "tab hidden → 0% CPU"
 *  target in the ticket. */
function useTabHidden(): boolean {
  const [hidden, setHidden] = useState<boolean>(() => {
    if (typeof document === "undefined") return false;
    return document.visibilityState === "hidden";
  });
  useEffect(() => {
    const onChange = (): void =>
      setHidden(document.visibilityState === "hidden");
    document.addEventListener("visibilitychange", onChange);
    return () => document.removeEventListener("visibilitychange", onChange);
  }, []);
  return hidden;
}
