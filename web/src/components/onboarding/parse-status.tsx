/* MT-293 — live, time-driven parse status strip.
 *
 * Replaces the visual-parser ReactFlow DAG (4 nodes lit on a 600 ms
 * timer) with a single strip whose width tracks elapsed time vs the
 * rolling P95 of recent parses. The copy flips at 30 s ("still going")
 * and 60 s ("close to a minute") so a slow LLM round-trip stops looking
 * frozen.
 *
 * No backend dependency: the rolling-P95 endpoint is optional. We
 * default to {p50: 12, p95: 25} from MT-293; the parent can override
 * via the `eta` prop once the route lands.
 */
"use client";

import { useEffect, useRef, useState } from "react";

import { cn } from "@/lib/utils";

export interface ParseStatusProps {
  /** True while autoProfile is in flight. Drives the timer. */
  running: boolean;
  /** True after onSuccess; hides the strip. */
  done: boolean;
  /** Set to a non-null value to render the failure recovery affordance.
   *  When provided, the strip yields its slot to the caller's recovery
   *  panel and the timer stops ticking. */
  errored?: boolean;
  /** Rolling parse-time stats. Falls back to MT-293's hard-coded
   *  defaults when the optional /onboarding/parse_eta route 5xxs. */
  eta?: { p50: number; p95: number };
}

const DEFAULT_ETA = { p50: 12, p95: 25 } as const;

export function ParseStatus({
  running,
  done,
  errored = false,
  eta = DEFAULT_ETA,
}: ParseStatusProps) {
  const [elapsed, setElapsed] = useState(0);
  const startedAt = useRef<number | null>(null);

  useEffect(() => {
    if (!running || done || errored) {
      startedAt.current = null;
      setElapsed(0);
      return;
    }
    if (startedAt.current === null) startedAt.current = Date.now();
    const tick = () => {
      const start = startedAt.current ?? Date.now();
      setElapsed(Math.max(0, (Date.now() - start) / 1000));
    };
    tick();
    const interval = window.setInterval(tick, 250);
    return () => window.clearInterval(interval);
  }, [running, done, errored]);

  if (errored) return null;
  if (done) {
    return (
      <div
        role="status"
        aria-live="polite"
        className="rounded-md border border-[var(--tier-applied)]/40 bg-[var(--tier-applied)]/10 px-3 py-2 text-xs text-foreground"
      >
        Done. Profile drafted in {Math.round(elapsed) || "a few"} s.
      </div>
    );
  }
  if (!running) return null;

  const seconds = Math.floor(elapsed);
  const ratio = Math.min(1, elapsed / Math.max(1, eta.p95));
  const copy =
    elapsed < 30
      ? `Reading your résumé… ${seconds} s`
      : elapsed < 60
        ? "Reading your résumé… still going. The model is busy."
        : "Reading your résumé… close to a minute — hang on.";

  return (
    <div
      role="status"
      aria-live="polite"
      className="grid gap-2 rounded-md border border-border bg-muted/30 px-3 py-2 text-xs"
    >
      <span>{copy}</span>
      <div
        aria-hidden
        className="relative h-1.5 overflow-hidden rounded-full bg-muted"
      >
        <span
          className={cn(
            "block h-full rounded-full transition-[width] duration-300 ease-out",
            elapsed < eta.p95
              ? "bg-[var(--tier-next)]"
              : "bg-[var(--tier-next)]/70",
          )}
          style={{ width: `${Math.round(ratio * 100)}%` }}
        />
      </div>
    </div>
  );
}
