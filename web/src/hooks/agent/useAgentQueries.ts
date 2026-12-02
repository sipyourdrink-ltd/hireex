/* `GET /agent/queries` hook — filters + cursor pagination (T-503).
 *
 *  All options default to `undefined`, which serialises to no query
 *  param, preserving the v1 single-arg call site (`useAgentQueries()`
 *  without args, or `useAgentQueries(limit)` via the legacy overload).
 *  The response keeps the `{items, total, next_cursor?}` shape so the
 *  optional `next_cursor` field costs consumers nothing. */
"use client";

import { useQuery } from "@tanstack/react-query";

import { listQueries, listQueryFacets } from "@/lib/agent/api";
import type {
  AgentFacetsResponse,
  QueryListResponse,
} from "@/lib/agent/types";

export interface UseAgentQueriesOptions {
  limit?: number;
  cursor?: string | null;
  channel?: string | null;
  intent?: string | null;
  q?: string | null;
  since?: string | null;
  until?: string | null;
}

export function useAgentQueries(
  opts: UseAgentQueriesOptions | number = {},
) {
  // Accept a plain number for the v1 call site (`useAgentQueries(50)`);
  // normalise to the options object internally.
  const resolved: UseAgentQueriesOptions =
    typeof opts === "number" ? { limit: opts } : opts;
  const {
    limit = 50,
    cursor,
    channel,
    intent,
    q,
    since,
    until,
  } = resolved;
  return useQuery<QueryListResponse>({
    queryKey: [
      "agent",
      "queries",
      { limit, cursor, channel, intent, q, since, until },
    ] as const,
    queryFn: () =>
      listQueries({ limit, cursor, channel, intent, q, since, until }),
  });
}

/** Distinct channel + intent values for the /queries filter-row dropdowns. */
export function useAgentQueryFacets() {
  return useQuery<AgentFacetsResponse>({
    queryKey: ["agent", "queries", "facets"] as const,
    queryFn: listQueryFacets,
    // Facets barely change; keep the cache fresh for 30 s so dropdowns
    // feel instant but eventually reflect new channels.
    staleTime: 30_000,
  });
}
