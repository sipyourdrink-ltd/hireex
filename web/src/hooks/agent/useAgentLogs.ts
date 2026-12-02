/* SSE log tail with auto-reconnect.
 *
 * `EventSource` will reconnect on its own for transient network drops,
 * but the FastAPI handler closes the stream when the request is
 * cancelled (e.g. dev-server reload). We layer a manual reconnect with
 * exponential backoff on top so the LogStream component stays live
 * across short backend restarts without a manual refresh.
 *
 * Frames are JSON objects emitted by `_sse_event_generator` in
 * `api/routes/agent.py` (one per `agent_audit_entries` row); heartbeat
 * lines start with `:` and are ignored. */
"use client";

import { useEffect, useRef, useState } from "react";

import { logsStreamUrl } from "@/lib/agent/api";
import type { AgentLogEvent } from "@/lib/agent/types";

export interface UseAgentLogsState {
  events: AgentLogEvent[];
  connected: boolean;
  /** Number of times the underlying `EventSource` has reconnected
   *  during this hook's lifetime. Useful for surfacing a "stream
   *  reconnecting…" indicator in the LogStream component. */
  reconnects: number;
  /** Drop the in-memory buffer (does not close the connection). */
  clear: () => void;
}

const MIN_BACKOFF_MS = 2_000;
const MAX_BACKOFF_MS = 30_000;
const BACKOFF_FACTOR = 1.5;

export function useAgentLogs(maxEvents = 500): UseAgentLogsState {
  const [events, setEvents] = useState<AgentLogEvent[]>([]);
  const [connected, setConnected] = useState<boolean>(false);
  const [reconnects, setReconnects] = useState<number>(0);
  const retryAttemptRef = useRef<number>(0);

  useEffect(() => {
    let es: EventSource | null = null;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const connect = (): void => {
      if (cancelled) return;
      es = new EventSource(logsStreamUrl());
      es.onopen = () => {
        if (cancelled) return;
        retryAttemptRef.current = 0;
        setConnected(true);
      };
      es.onmessage = (e: MessageEvent<string>) => {
        if (cancelled) return;
        const raw = e.data;
        if (!raw || raw.startsWith(":")) return; // heartbeat
        try {
          const parsed = JSON.parse(raw) as AgentLogEvent;
          setEvents((prev) => {
            const next = prev.concat(parsed);
            return next.length > maxEvents
              ? next.slice(next.length - maxEvents)
              : next;
          });
        } catch {
          // malformed frame — ignore rather than crash the stream
        }
      };
      es.onerror = () => {
        if (cancelled) return;
        setConnected(false);
        es?.close();
        es = null;
        const attempt = retryAttemptRef.current;
        retryAttemptRef.current = attempt + 1;
        const backoff = Math.min(
          MIN_BACKOFF_MS * Math.pow(BACKOFF_FACTOR, attempt),
          MAX_BACKOFF_MS,
        );
        setReconnects((r) => r + 1);
        timer = setTimeout(connect, backoff);
      };
    };

    connect();

    return () => {
      cancelled = true;
      if (timer != null) clearTimeout(timer);
      es?.close();
    };
  }, [maxEvents]);

  return {
    events,
    connected,
    reconnects,
    clear: () => setEvents([]),
  };
}
