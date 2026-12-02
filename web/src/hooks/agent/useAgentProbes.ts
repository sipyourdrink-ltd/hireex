/* `GET /agent/probes` hook — filters + cursor pagination (T-503).
 *
 *  Extends the v1 `{kind, limit}` shape with `since`, `until`, `model`,
 *  `verdict_kind`, and a cursor. The legacy single-arg options call
 *  (`useAgentProbes({kind})`) keeps working verbatim — every new field
 *  defaults to `undefined`. */
"use client";

import { useQuery } from "@tanstack/react-query";

import { listProbeFacets, listProbes } from "@/lib/agent/api";
import type {
  AgentFacetsResponse,
  ProbeKind,
  ProbeListResponse,
} from "@/lib/agent/types";

export interface UseAgentProbesOptions {
  kind?: ProbeKind | null;
  limit?: number;
  cursor?: string | null;
  since?: string | null;
  until?: string | null;
  model?: string | null;
  verdict_kind?: string | null;
}

export function useAgentProbes(opts: UseAgentProbesOptions = {}) {
  const kind = opts.kind ?? null;
  const limit = opts.limit ?? 50;
  const { cursor, since, until, model, verdict_kind } = opts;
  return useQuery<ProbeListResponse>({
    queryKey: [
      "agent",
      "probes",
      { kind, limit, cursor, since, until, model, verdict_kind },
    ] as const,
    queryFn: () =>
      listProbes({
        kind,
        limit,
        cursor,
        since,
        until,
        model,
        verdict_kind,
      }),
  });
}

/** Distinct kind / model / verdict values for the /probes filter row. */
export function useAgentProbeFacets() {
  return useQuery<AgentFacetsResponse>({
    queryKey: ["agent", "probes", "facets"] as const,
    queryFn: listProbeFacets,
    staleTime: 30_000,
  });
}
