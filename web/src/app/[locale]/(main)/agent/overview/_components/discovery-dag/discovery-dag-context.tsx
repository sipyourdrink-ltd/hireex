/* React context that ferries particle queue + pulse state from the
 *  root `<DiscoveryDag>` to deep-nested ReactFlow nodes and edges.
 *
 *  ReactFlow renders custom nodes/edges via a data-driven prop channel
 *  (`data`). For particles we'd have to stuff the entire particle list
 *  into every edge's `data` and diff on every emission — costly. A
 *  context keyed on `edgeId → particles[]` costs one subscription per
 *  edge/node instead and fits the 40-particle budget comfortably. */
"use client";

import { createContext } from "react";

import type { DagParticle, DagPulseState } from "./types";

export interface DagContextValue {
  readonly particlesByEdge: ReadonlyMap<string, DagParticle[]>;
  readonly pulse: DagPulseState;
}

export const DagContext = createContext<DagContextValue | null>(null);
