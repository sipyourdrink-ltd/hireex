/* MT-06 — Thin progress strip for the first ingest+score run.
 *
 * Subscribes to `GET /onboarding/first_run/{id}/events` SSE — that
 * endpoint is owned by MT-11, this component implements the
 * consumer-side contract:
 *
 *     event: progress
 *     data: { "scanned": 42, "total_estimate": 320, "found": 18 }
 *
 *     event: tick
 *     data: { "channel": "greenhouse", "elapsed_ms": 1820 }
 *
 *     event: done
 *     data: { "found": 412, "scored": 412, "duration_ms": 91230 }
 *
 * Until MT-11 lands, mounting the strip without an SSE feed is
 * harmless: the strip stays in its initial "Starting your first scan…"
 * state and the page can still render.
 */
"use client";

import { useEffect, useRef, useState } from "react";

import { UpgradeAnchor } from "@/components/upsell/UpgradeAnchor";
import { API_BASE } from "@/lib/api";
import { usePlan } from "@/lib/plan"; // TODO(MT-08)

// MT-616: SSE reconnect schedule on transport error. Mirrors the
// pattern in ``hooks/use-log-stream.ts`` — a single retry per blip
// with exponential back-off capped at 10 s so a flaky cell signal
// recovers within ~4 s of restoration instead of permanently freezing
// the strip.
const _SSE_RETRY_BACKOFF_MS: readonly number[] = [
  1_000, 2_000, 4_000, 8_000, 10_000,
];

interface ProgressEvent {
  scanned: number;
  total_estimate: number;
  found: number;
}

interface DoneEvent {
  found: number;
  scored: number;
  duration_ms: number;
}

export interface ScanProgressStripProps {
  firstRunId: string;
}

export function ScanProgressStrip({ firstRunId }: ScanProgressStripProps) {
  const { plan } = usePlan(); // TODO(MT-08)
  const [progress, setProgress] = useState<ProgressEvent | null>(null);
  const [done, setDone] = useState<DoneEvent | null>(null);
  const [flash, setFlash] = useState(false);

  // MT-616: track the flash + SSE-reconnect timer handles so an
  // unmount cancels them — otherwise the strip leaks setState calls
  // on every onboarding wizard step advance.
  const flashTimerRef = useRef<number | null>(null);
  const reconnectTimerRef = useRef<number | null>(null);
  const reconnectAttemptRef = useRef<number>(0);

  useEffect(() => {
    if (!firstRunId) return;
    const url = `${API_BASE}/onboarding/first_run/${firstRunId}/events`;
    let source: EventSource | null = null;
    let cancelled = false;

    function connect(): void {
      if (cancelled) return;
      try {
        source = new EventSource(url, { withCredentials: true });
      } catch {
        return; // Browser without SSE; render the static state.
      }
      source.addEventListener("progress", (e) => {
        try {
          const data = JSON.parse((e as MessageEvent).data) as ProgressEvent;
          setProgress(data);
          // Free users see the corner anchor every 30 jobs scanned.
          if (plan === "free" && data.scanned > 0 && data.scanned % 30 === 0) {
            setFlash(true);
            // Cancel a still-pending flash before scheduling the next.
            if (flashTimerRef.current !== null) {
              window.clearTimeout(flashTimerRef.current);
            }
            flashTimerRef.current = window.setTimeout(() => {
              setFlash(false);
              flashTimerRef.current = null;
            }, 3000);
          }
        } catch {
          /* ignore malformed payloads — the strip never blocks the page. */
        }
      });
      source.addEventListener("done", (e) => {
        try {
          const data = JSON.parse((e as MessageEvent).data) as DoneEvent;
          setDone(data);
        } catch {
          /* ignore */
        }
        window.dispatchEvent(
          new CustomEvent("hireex:first_run_done", { detail: { firstRunId } }),
        );
        source?.close();
      });
      source.addEventListener("error", () => {
        // MT-616: schedule a single retry with exponential back-off
        // instead of dropping silently — a flaky cell signal used to
        // freeze the strip on "Starting your first scan…" forever.
        source?.close();
        source = null;
        if (cancelled) return;
        const attempt = reconnectAttemptRef.current;
        const delay = _SSE_RETRY_BACKOFF_MS[
          Math.min(attempt, _SSE_RETRY_BACKOFF_MS.length - 1)
        ];
        reconnectAttemptRef.current = attempt + 1;
        reconnectTimerRef.current = window.setTimeout(() => {
          reconnectTimerRef.current = null;
          connect();
        }, delay);
      });
    }

    connect();
    return () => {
      cancelled = true;
      source?.close();
      if (flashTimerRef.current !== null) {
        window.clearTimeout(flashTimerRef.current);
        flashTimerRef.current = null;
      }
      if (reconnectTimerRef.current !== null) {
        window.clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
    };
  }, [firstRunId, plan]);

  const message = (() => {
    if (done) return `Found ${done.found} jobs. Scoring complete.`;
    if (progress) {
      const total = progress.total_estimate || 0;
      return `Scanning ${total || "…"} jobs. ${progress.found} found so far.`;
    }
    return "Starting your first scan…";
  })();

  return (
    <div
      role="status"
      aria-live="polite"
      data-testid="scan-progress-strip"
      data-done={done ? "true" : "false"}
      className="hx-scan-strip relative flex h-9 items-center justify-between gap-3 border-b border-border bg-muted/40 px-4 text-xs"
    >
      <span className="hx-scan-strip__msg">{message}</span>
      {flash && (
        <div
          data-testid="scan-strip-flash"
          className="absolute right-3 top-1/2 -translate-y-1/2"
        >
          <UpgradeAnchor
            scenario="post_onboarding_free_to_plus"
            mode="strip-flash"
            suggestedPlan="plus"
          />
        </div>
      )}
    </div>
  );
}
