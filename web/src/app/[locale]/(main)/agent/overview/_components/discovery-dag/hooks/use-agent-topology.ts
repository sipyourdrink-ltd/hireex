/* Project `/agent/status` counts onto topology nodes.
 *
 * Only the handful of nodes that have a natural scalar readout get
 * counts — the rest stay undefined so the node card simply omits the
 * counter. Pulse frequency is derived from the running/paused state:
 * 0.15 Hz when idle, 0.6 Hz when running, monochrome when paused. */
"use client";

import { useMemo } from "react";

import { useAgentStatus } from "@/hooks/agent/useAgentStatus";

import type { DagNodeCounts, DagPulseState } from "../types";

export interface UseAgentTopologyState {
  readonly counts: DagNodeCounts;
  readonly pulse: DagPulseState;
  readonly running: boolean;
  readonly paused: boolean;
  readonly isPending: boolean;
  readonly isError: boolean;
}

const PULSE_IDLE_HZ = 0.15;
const PULSE_RUNNING_HZ = 0.6;

export function useAgentTopology(
  reducedMotion: boolean,
  hidden: boolean,
): UseAgentTopologyState {
  const { data, isPending, isError } = useAgentStatus();
  const running = Boolean(data?.running);
  const paused = Boolean(data?.paused);

  const counts = useMemo<DagNodeCounts>(() => {
    if (!data) return {};
    return {
      "bk:companies_tracked": data.companies_tracked,
      "bk:companies_dormant": data.companies_dormant,
      "bk:seed_queries": data.priority_queue_length,
      "sink:agent_postings": data.last_tick_report?.new_postings ?? undefined,
      "sink:job_listings": data.last_tick_report?.verified_postings ?? undefined,
    };
  }, [data]);

  const pulse = useMemo<DagPulseState>(() => {
    const mode: DagPulseState["mode"] = paused
      ? "paused"
      : running
        ? "running"
        : "idle";
    const hz = mode === "running" ? PULSE_RUNNING_HZ : PULSE_IDLE_HZ;
    return { mode, hz, reducedMotion, hidden };
  }, [paused, running, reducedMotion, hidden]);

  return { counts, pulse, running, paused, isPending, isError };
}
