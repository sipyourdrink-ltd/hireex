/* `GET /agent/signals?channel=&since=` hook. Inputs are kept in the
 *  query key so the table refetches when the operator flips a filter. */
"use client";

import { useQuery } from "@tanstack/react-query";

import { listSignals } from "@/lib/agent/api";
import type { SignalListResponse } from "@/lib/agent/types";

export interface UseAgentSignalsOptions {
  channel?: string | null;
  since?: string | null;
  limit?: number;
}

export function useAgentSignals(opts: UseAgentSignalsOptions = {}) {
  const channel = opts.channel ?? null;
  const since = opts.since ?? null;
  const limit = opts.limit ?? 100;
  return useQuery<SignalListResponse>({
    queryKey: ["agent", "signals", { channel, since, limit }] as const,
    queryFn: () => listSignals({ channel, since, limit }),
  });
}
