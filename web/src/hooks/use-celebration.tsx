/* MT-106 + MT-309 — Celebration hook for daily-shortlist surfaces.
 *
 * Lifts the ``justChangedId`` + ``offerBurst`` peak-moment cosmetics
 * out of ``jobs-page-client.tsx`` so ``triage-page-client.tsx`` can
 * mount the same retention loop without forking the bookkeeping.
 *
 * Owns:
 *   - ``justChangedId``: a transient row id used by row badges to
 *     pulse on the apply / offer commit (900 ms).
 *   - ``offerBurst``: a timestamp that re-mounts the sparkle overlay
 *     on every commit and clears 700 ms later.
 *   - MT-309: ``triggerHaptic()`` fires the iOS / Android vibrate
 *     pulse on commit. Honours ``prefers-reduced-motion`` (off for
 *     reduced-motion users) and silently no-ops on platforms without
 *     ``navigator.vibrate``.
 *
 * Provides the ``<OfferSparkleBurst>`` component as a re-export so
 * call sites mount it once near the bottom of their tree:
 *   ``{offerBurst > 0 && <OfferSparkleBurst key={offerBurst} />}``
 */
"use client";

import * as React from "react";
import type { CSSProperties } from "react";

import type { JobAction } from "@/lib/api";

/** Public hook surface returned by ``useCelebration``. */
export interface CelebrationApi {
  /** Most recently applied / offered row id (or null when idle).
   *  Drives the per-row pulse keyframe. */
  justChangedId: number | null;
  /** Non-zero timestamp while the sparkle overlay is mounted; the
   *  caller passes it to ``<OfferSparkleBurst key={offerBurst} />`` so
   *  re-fires re-mount the component. */
  offerBurst: number;
  /** Fire the celebration keyed to a successful mark-action. Caller
   *  passes the mutation args. */
  fire: (id: number, action: JobAction) => void;
  /** Companion animation overlay — render once at the page root. */
  OfferBurst: React.FC;
}

const PULSE_MS = 900;
const BURST_MS = 700;
/** Default haptic pulse — short tap that mirrors the iOS Haptics
 *  ``impactOccurred(.light)`` weight without overdoing it. */
const HAPTIC_PULSE_MS = 24;

/** Detect reduced-motion at call time so we silence haptics for users
 *  who explicitly opted out of motion. SSR-safe — returns ``false``
 *  on the server. */
function prefersReducedMotion(): boolean {
  if (typeof window === "undefined") return false;
  try {
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

/** Best-effort haptic. ``navigator.vibrate`` is widely supported on
 *  Android Chrome; on iOS Safari it lands behind a feature flag the
 *  user enables in Settings. We fire and forget — no console noise
 *  when the platform refuses. */
function triggerHaptic(ms: number = HAPTIC_PULSE_MS): void {
  if (typeof navigator === "undefined") return;
  if (prefersReducedMotion()) return;
  const v: ((p: number | number[]) => boolean) | undefined = (
    navigator as unknown as { vibrate?: (p: number | number[]) => boolean }
  ).vibrate;
  if (typeof v === "function") {
    try {
      v.call(navigator, ms);
    } catch {
      /* Some browsers block vibrate without a user gesture; ignore. */
    }
  }
}

/** Hook — returns the celebration API and an inline ``OfferBurst``
 *  component for the caller to render. */
export function useCelebration(): CelebrationApi {
  const [justChangedId, setJustChangedId] = React.useState<number | null>(null);
  const [offerBurst, setOfferBurst] = React.useState<number>(0);

  // Fire the pulse + sparkle for committing actions only. ``applied``
  // and ``offer`` are the two states the original sparkle code lit up;
  // we keep that vocabulary for parity. ``next`` (queue) deliberately
  // skips celebration — the user committed to nothing yet.
  const fire = React.useCallback((id: number, action: JobAction) => {
    if (action === "applied" || action === "offer") {
      setJustChangedId(id);
      triggerHaptic(action === "offer" ? 50 : HAPTIC_PULSE_MS);
      window.setTimeout(() => {
        setJustChangedId((cur) => (cur === id ? null : cur));
      }, PULSE_MS);
    }
    if (action === "offer") {
      const ts = Date.now();
      setOfferBurst(ts);
      window.setTimeout(() => {
        setOfferBurst((cur) => (cur === ts ? 0 : cur));
      }, BURST_MS);
    }
  }, []);

  return { justChangedId, offerBurst, fire, OfferBurst: OfferSparkleBurst };
}

/** Tiny celebratory overlay on "Mark offer". Identical sprite + timing
 *  contract as the original ``OfferSparkleBurst`` in
 *  ``jobs-page-client.tsx`` so behaviour is byte-equivalent across
 *  ``/triage`` and the legacy ``/applied`` route. */
export function OfferSparkleBurst(): React.ReactElement {
  const sparkles = Array.from({ length: 10 }, (_, i) => ({
    dx: (i - 4.5) * 14 + (i % 2 === 0 ? 6 : -6),
    delay: i * 30,
    char: i % 3 === 0 ? "✨" : i % 3 === 1 ? "✦" : "✧",
  }));
  return (
    <div
      aria-hidden
      className="pointer-events-none fixed inset-0 z-40 flex items-center justify-center"
    >
      <div className="relative">
        {sparkles.map((s, i) => (
          <span
            key={i}
            className="absolute left-0 top-0 text-2xl"
            style={
              {
                "--dx": `${s.dx}px`,
                animation: `sparkle-rise 700ms var(--ease-out) ${s.delay}ms both`,
              } as CSSProperties
            }
          >
            {s.char}
          </span>
        ))}
      </div>
    </div>
  );
}
