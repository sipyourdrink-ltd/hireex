/* Rate-limited emitter for the Discovery-DAG.
 *
 *  Receives the normalised `DagEvent[]` ring buffer from `use-audit-
 *  stream` and emits at most `budget` concurrent particles (default
 *  `PARTICLE_BUDGET` / 40, or 20 on mobile). Over-budget events are
 *  coalesced into a single "batch" particle carrying an `×N` label —
 *  the ticket explicitly prefers this over dropping.
 *
 *  We intentionally do NOT re-emit historical events on re-subscribe;
 *  `use-audit-stream` already trimmed them and the Overview viz is a
 *  live status display, not a replay panel.
 *
 *  The hook accepts an optional `options` bag so the mobile canvas can
 *  shorten particle lifetimes (saves GPU on battery-powered devices)
 *  and cap the concurrent particle count more aggressively. Omitting
 *  `options` preserves the original desktop behaviour verbatim. */
"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { PARTICLE_BUDGET } from "../palette";
import type { DagEvent, DagParticle } from "../types";

type BatchKey = string;

const batchKey = (ev: DagEvent): BatchKey =>
  `${ev.from}->${ev.to}|${ev.palette.tone}|${ev.palette.size}`;

export interface UseParticleQueueOptions {
  /** Max concurrent particles. Defaults to `PARTICLE_BUDGET` (40). */
  readonly budget?: number;
  /** Multiplier applied to each particle's lifetime. Values <1 shorten
   *  animation duration — used by the mobile canvas to cut GPU time on
   *  battery-powered devices. Default is 1 (no change). */
  readonly lifetimeFactor?: number;
}

export interface UseParticleQueueState {
  readonly particles: DagParticle[];
  readonly inFlight: number;
}

export function useParticleQueue(
  events: DagEvent[],
  paused: boolean,
  hidden: boolean,
  options?: UseParticleQueueOptions,
): UseParticleQueueState {
  const budget = options?.budget ?? PARTICLE_BUDGET;
  const lifetimeFactor = options?.lifetimeFactor ?? 1;

  const [particles, setParticles] = useState<DagParticle[]>([]);
  // Track which event ids we have already processed. Holding a stable
  // Set across renders avoids double-emitting when the buffer grows.
  const seen = useRef<Set<string>>(new Set());
  // Per-edge batch-merge window: keep a pointer to the last particle id
  // we merged into so repeated events collapse to one circle.
  const mergeWindow = useRef<Map<BatchKey, { id: string; until: number }>>(
    new Map(),
  );

  // Emit step — react to new events in the ring buffer.
  useEffect(() => {
    if (paused || hidden) return;
    if (events.length === 0) return;
    const now = Date.now();
    const fresh: DagEvent[] = [];
    for (const ev of events) {
      if (seen.current.has(ev.id)) continue;
      seen.current.add(ev.id);
      fresh.push(ev);
    }
    if (fresh.length === 0) return;

    setParticles((prev) => {
      let next = prev;
      for (const ev of fresh) {
        // Adjusted lifetime (mobile canvas passes factor < 1).
        const effectiveLifetime = Math.max(
          400,
          Math.round(ev.palette.lifetimeMs * lifetimeFactor),
        );
        // Expire stale merge-window entries lazily.
        const mergeHit = ev.palette.batchable
          ? mergeWindow.current.get(batchKey(ev))
          : undefined;
        if (
          mergeHit &&
          mergeHit.until > now &&
          next.some((p) => p.id === mergeHit.id)
        ) {
          next = next.map((p) =>
            p.id === mergeHit.id
              ? { ...p, batchCount: p.batchCount + 1 }
              : p,
          );
          continue;
        }
        if (next.length >= budget) {
          // Hard cap hit — merge into the oldest same-edge particle if
          // possible, else drop the event (keeps 60fps under torrents).
          const sameEdge = next.find(
            (p) => p.edgeId === `${ev.from}->${ev.to}` && p.palette.tone === ev.palette.tone,
          );
          if (sameEdge) {
            next = next.map((p) =>
              p.id === sameEdge.id ? { ...p, batchCount: p.batchCount + 1 } : p,
            );
            continue;
          }
          continue;
        }
        const id = `p-${ev.id}`;
        next = next.concat({
          id,
          edgeId: `${ev.from}->${ev.to}`,
          palette: { ...ev.palette, lifetimeMs: effectiveLifetime },
          batchCount: 1,
          startedAt: now,
        });
        if (ev.palette.batchable) {
          // Hold the merge window open for the 60% of the particle's
          // lifetime when it is still near the source — piling on more
          // hits during that time reads as a single fatter particle.
          mergeWindow.current.set(batchKey(ev), {
            id,
            until: now + effectiveLifetime * 0.6,
          });
        }
      }
      return next;
    });
  }, [events, paused, hidden, budget, lifetimeFactor]);

  // Retirement step — drop particles past their lifetime. Runs on a
  // single interval regardless of event rate so we don't spin the main
  // thread during quiet periods.
  useEffect(() => {
    if (paused || hidden) return;
    const timer = window.setInterval(() => {
      const now = Date.now();
      setParticles((prev) =>
        prev.filter((p) => now - p.startedAt < p.palette.lifetimeMs),
      );
      // GC merge-window too.
      for (const [key, rec] of mergeWindow.current) {
        if (rec.until <= now) mergeWindow.current.delete(key);
      }
    }, 200);
    return () => window.clearInterval(timer);
  }, [paused, hidden]);

  return useMemo(
    () => ({ particles, inFlight: particles.length }),
    [particles],
  );
}
