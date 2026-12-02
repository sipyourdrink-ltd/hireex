/* `GET /agent/status` poller. Refetch cadence is 1s while the agent is
 *  running so the Overview tab always reflects fresh tick reports;
 *  scaled back to 5s when idle to avoid hammering the SQL count
 *  queries the route runs on every poll. */
"use client";

import { useQuery } from "@tanstack/react-query";

import { getAgentStatus } from "@/lib/agent/api";
import type { AgentStatus } from "@/lib/agent/types";

export const AGENT_STATUS_QUERY_KEY = ["agent", "status"] as const;

export function useAgentStatus(options?: { enabled?: boolean }) {
  return useQuery<AgentStatus>({
    queryKey: AGENT_STATUS_QUERY_KEY,
    queryFn: getAgentStatus,
    refetchInterval: (query) => (query.state.data?.running ? 1_000 : 5_000),
    enabled: options?.enabled ?? true,
  });
}
