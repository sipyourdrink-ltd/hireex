/* Type contract for the Discovery-DAG viz (VIZ-01).
 *
 * The DAG is purely client-side: it derives its nodes from a static
 * topology (see `topology.ts`) and its particles from the already-
 * existing `/agent/logs/stream` SSE feed. Types here are the wire
 * layer between the SSE hook, the particle queue and ReactFlow. */

/** Canonical node identifier. Matches the column slots defined in
 *  `topology.ts`. String-keyed so the palette table can switch on it. */
export type DagNodeId =
  | "ch:yc_batch"
  | "ch:funding_rss"
  | "ch:hn"
  | "ch:conf_speaker"
  | "ch:x_post"
  | "ch:github_contrib"
  | "ch:employee_update"
  | "bk:seed_queries"
  | "bk:companies_tracked"
  | "bk:companies_dormant"
  | "bk:path_a_ats"
  | "bk:path_b_schema_org"
  | "bk:path_c_html"
  | "bk:path_d_llm"
  | "bk:dedup_l1"
  | "bk:dedup_l2"
  | "bk:dedup_l3"
  | "sink:agent_postings"
  | "sink:job_listings";

/** DAG column buckets — drive x-positions + the optional header strip. */
export type DagColumn =
  | "channels"
  | "queries"
  | "companies"
  | "extraction"
  | "dedup"
  | "sinks";

/** Node category — picks which ReactFlow custom-node component renders
 *  the card (channel / bucket / sink share a shape but differ visually). */
export type DagNodeKind = "channel" | "bucket" | "sink";

/** Tone tokens from the oat-milk preset — every colour the DAG ever
 *  emits lives here. Widget CSS refers to `var(--tier-*)` through these. */
export type DagTone =
  | "ink"
  | "applied" // olive
  | "next" // terracotta
  | "maybe" // mustard
  | "skip" // muted ink
  | "teal"
  | "destructive";

/** Size bucket maps to a pixel radius + glow. Kept tiny on purpose so
 *  the 40-particle budget stays readable — "large" is a flare, not a moon. */
export type ParticleSize = "small" | "medium" | "large";

/** A fully-resolved visual recipe for a particle. The palette table
 *  collapses audit events into one of these records so the renderer
 *  does not have to branch on event kind. */
export interface ParticlePalette {
  readonly tone: DagTone;
  readonly size: ParticleSize;
  readonly lifetimeMs: number;
  /** Whether multiple same-kind hits within the budget window may be
   *  coalesced into a single batch particle. */
  readonly batchable: boolean;
}

/** Static topology node — position + kind + display tone + deep-link. */
export interface DagNodeSpec {
  readonly id: DagNodeId;
  readonly kind: DagNodeKind;
  readonly column: DagColumn;
  readonly label: string;
  /** Sub-label, e.g. the channel slug or ATS name. Shown under `label`. */
  readonly sublabel?: string;
  readonly tone: DagTone;
  /** Optional click-through. If omitted the node has no cursor-pointer. */
  readonly deepLink?: string;
}

/** Edge spec — source + target + optional kind-label for the SVG path. */
export interface DagEdgeSpec {
  readonly id: string;
  readonly source: DagNodeId;
  readonly target: DagNodeId;
}

/** A single particle traveling the DAG. Produced by `use-particle-queue`
 *  in response to SSE events; consumed by the edge renderer. */
export interface DagParticle {
  readonly id: string;
  readonly edgeId: string;
  readonly palette: ParticlePalette;
  /** Budget-coalesced count. `1` for a normal particle, N>1 means the
   *  renderer should draw a thicker circle with a "×N" label. */
  readonly batchCount: number;
  /** Epoch-ms — used to retire expired particles in the store. */
  readonly startedAt: number;
}

/** Normalised DAG event. `from_node` / `to_node` point at real node IDs
 *  in `topology.ts` — the SSE→DAG mapper decides which channel slug
 *  maps to which node, and also provides a sensible default when the
 *  audit frame lacks an explicit channel. */
export interface DagEvent {
  readonly id: string;
  readonly ts: string | null;
  readonly event: string;
  readonly from: DagNodeId;
  readonly to: DagNodeId;
  readonly palette: ParticlePalette;
  /** Original audit `ref_ids` passthrough, for the hover side-panel. */
  readonly refIds?: Record<string, unknown>;
}

/** Live pulse state — the running/idle/paused gate for every animated
 *  element on the canvas. Exposed as a context to every node. */
export interface DagPulseState {
  readonly mode: "idle" | "running" | "paused";
  readonly hz: number;
  /** Whether the user prefers reduced motion — the edge renderer skips
   *  travel animation in that case. */
  readonly reducedMotion: boolean;
  /** Whether the tab is currently hidden — all animation pauses. */
  readonly hidden: boolean;
}

/** `/agent/status`-derived counts for the bucket nodes. Keys are a
 *  subset of `DagNodeId` — the other nodes just don't show a count. */
export type DagNodeCounts = Partial<Record<DagNodeId, number>>;
