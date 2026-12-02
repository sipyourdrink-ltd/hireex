/* `GET /agent/tools/tavily/metrics` poller (T-507).
 *
 *  Refetched every 5s — fast enough that the "last call 4s ago" label
 *  on the Overview tool-status block stays fresh without hammering the
 *  Redis hash read. Returns `{status: "not_configured", ...}` when no
 *  Tavily key resolves, so the UI can render the "not configured" pill
 *  without a secondary fetch. */
"use client";

import { useQuery } from "@tanstack/react-query";

import { getTavilyStatus } from "@/lib/agent/api";
import type { TavilyStatus } from "@/lib/agent/types";

export const TAVILY_STATUS_QUERY_KEY = ["agent", "tools", "tavily"] as const;

export function useTavilyStatus() {
  return useQuery<TavilyStatus>({
    queryKey: TAVILY_STATUS_QUERY_KEY,
    queryFn: getTavilyStatus,
    refetchInterval: 5_000,
  });
}
