"use client";

import { useCallback, useEffect, useRef, useState } from "react";

const BASE = process.env.NEXT_PUBLIC_API_BASE ?? "http://127.0.0.1:8000";
const MAX_LINES = 2000;

// Reconnect backoff: EventSource auto-reconnects but browsers retry as fast
// as a few hundred ms, which spams the API when the backend is actually
// down. We close the stream ourselves on error and reopen with exponential
// backoff capped at 30 s.
const RECONNECT_BASE_MS = 1000;
const RECONNECT_MAX_MS = 30_000;

export type LogStreamEvent = { ts: number; text: string };

/**
 * Subscribe to `/procs/{name}/logs/stream` via `EventSource`. Holds up to
 * `MAX_LINES` plain-text lines (newest last) so the `<LogViewer />` can
 * render them directly. `connected` flips true on `onopen`, false on
 * `onerror`. On error we explicitly close the EventSource and schedule a
 * reconnect with exponential backoff — the native auto-reconnect is too
 * aggressive against an offline backend and floods the server logs.
 *
 * `clear()` resets the local ring buffer without dropping the EventSource
 * connection — useful when the operator wants a clean viewer.
 */
export function useLogStream(name: "ingest" | "score"): {
  lines: string[];
  connected: boolean;
  clear: () => void;
} {
  const [lines, setLines] = useState<string[]>([]);
  const [connected, setConnected] = useState(false);
  const sourceRef = useRef<EventSource | null>(null);
  const retryRef = useRef<number>(0);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    let cancelled = false;

    const clearTimer = () => {
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };

    const closeSource = () => {
      if (sourceRef.current) {
        sourceRef.current.close();
        sourceRef.current = null;
      }
    };

    const connect = () => {
      if (cancelled) return;
      closeSource();
      const es = new EventSource(`${BASE}/procs/${name}/logs/stream`);
      sourceRef.current = es;
      es.onopen = () => {
        if (cancelled) return;
        // Fresh session: reset retry counter and drop any stale buffered
        // lines so the viewer shows exactly the new stream's tail+live
        // frames (backend replays the ring buffer on subscribe).
        retryRef.current = 0;
        setConnected(true);
        setLines([]);
      };
      es.onmessage = (ev) => {
        try {
          const data = JSON.parse(ev.data) as LogStreamEvent;
          setLines((prev) => {
            const next = [...prev, data.text];
            return next.length > MAX_LINES ? next.slice(-MAX_LINES) : next;
          });
        } catch {
          // malformed frame — ignore
        }
      };
      es.onerror = () => {
        if (cancelled) return;
        setConnected(false);
        // Close + schedule an explicit retry with backoff so we are not at
        // the mercy of the browser's native retry cadence.
        closeSource();
        const attempt = retryRef.current;
        const delay = Math.min(
          RECONNECT_MAX_MS,
          RECONNECT_BASE_MS * 2 ** attempt,
        );
        retryRef.current = attempt + 1;
        clearTimer();
        timerRef.current = setTimeout(connect, delay);
      };
    };

    connect();

    return () => {
      cancelled = true;
      clearTimer();
      closeSource();
      setConnected(false);
    };
  }, [name]);

  const clear = useCallback(() => setLines([]), []);

  return { lines, connected, clear };
}
