/* Normalised audit-event stream for the Discovery-DAG.
 *
 * Reuses the same `/agent/logs/stream` SSE the Logs tab subscribes to,
 * but performs three value-adds on top:
 *
 *   1. maps each raw frame through `palette.ts` so consumers see the
 *      already-typed `DagEvent` shape rather than the wire `AgentLogEvent`;
 *   2. caps history at 1000 rows inside a ring-style splice so the store
 *      never grows unbounded during a long-running session;
 *   3. pauses intake when the browser tab is hidden — on return, the
 *      oldest-buffered events are discarded so a 30-minute away-from-
 *      tab run doesn't re-emit 1000 particles at once.
 *
 * We intentionally do NOT reuse `useAgentLogs` — the Logs tab owns that
 * hook and depends on its exact buffering semantics. Instead we
 * `EventSource`-connect afresh, which is cheap (both endpoints are the
 * same URL; browsers share the underlying HTTP connection). */
"use client";

import { useEffect, useRef, useState } from "react";

import { logsStreamUrl } from "@/lib/agent/api";
import type { AgentLogEvent } from "@/lib/agent/types";

import { mapFrameToDagEvent } from "../palette";
import type { DagEvent } from "../types";

const RING_CAPACITY = 1_000;
const MIN_BACKOFF_MS = 2_000;
const MAX_BACKOFF_MS = 30_000;
const BACKOFF_FACTOR = 1.5;

export interface UseAuditStreamState {
  readonly events: DagEvent[];
  readonly connected: boolean;
  readonly lastDestructiveAt: number | null;
}

/** Subscribe to `/agent/logs/stream`, normalise each frame and keep the
 *  last `RING_CAPACITY` events around for hover-side-panel lookups. */
export function useAuditStream(): UseAuditStreamState {
  const [events, setEvents] = useState<DagEvent[]>([]);
  const [connected, setConnected] = useState<boolean>(false);
  const [lastDestructiveAt, setLastDestructiveAt] = useState<number | null>(
    null,
  );
  const counter = useRef<number>(0);

  useEffect(() => {
    let es: EventSource | null = null;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let retryAttempt = 0;

    const onVisibilityChange = (): void => {
      // When the tab comes back we keep the SSE connection that the
      // browser has already been buffering; we simply trim anything
      // older than 60s so a long absence doesn't flood the queue.
      if (document.visibilityState === "visible") {
        const cutoff = Date.now() - 60_000;
        setEvents((prev) =>
          prev.filter((e) => !e.ts || Date.parse(e.ts) >= cutoff),
        );
      }
    };

    const connect = (): void => {
      if (cancelled) return;
      es = new EventSource(logsStreamUrl());
      es.onopen = () => {
        if (cancelled) return;
        retryAttempt = 0;
        setConnected(true);
      };
      es.onmessage = (e: MessageEvent<string>) => {
        if (cancelled) return;
        const raw = e.data;
        if (!raw || raw.startsWith(":")) return;
        let parsed: AgentLogEvent;
        try {
          parsed = JSON.parse(raw) as AgentLogEvent;
        } catch {
          return;
        }
        if (parsed.event === "probe_all_tiers_exhausted") {
          setLastDestructiveAt(Date.now());
          return;
        }
        const mapped = mapFrameToDagEvent(
          {
            event: parsed.event,
            ts: parsed.ts,
            refIds: parsed.ref_ids,
          },
          counter.current++,
        );
        if (!mapped) return;
        setEvents((prev) => {
          const next = prev.concat(mapped);
          return next.length > RING_CAPACITY
            ? next.slice(next.length - RING_CAPACITY)
            : next;
        });
      };
      es.onerror = () => {
        if (cancelled) return;
        setConnected(false);
        es?.close();
        es = null;
        const backoff = Math.min(
          MIN_BACKOFF_MS * Math.pow(BACKOFF_FACTOR, retryAttempt),
          MAX_BACKOFF_MS,
        );
        retryAttempt += 1;
        timer = setTimeout(connect, backoff);
      };
    };

    connect();
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      cancelled = true;
      if (timer != null) clearTimeout(timer);
      es?.close();
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, []);

  return { events, connected, lastDestructiveAt };
}
