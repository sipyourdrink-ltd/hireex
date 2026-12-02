/* MT-08 + MT-105 + MT-305 — `usePlan()` hook: client-side tier reader.
 *
 * Reads `useCurrentUser()` (auth.ts) and the same `/api/auth/me` proxy
 * that surfaces `{plan_tier, plan_renews_at, caps_remaining,
 * daily_window_resets_at}` per the backend `GET /auth/session` contract
 * (api/routes/auth.py).
 *
 * MT-105: ``decrementCap()`` lets call sites pre-empt the next session
 * refetch by mutating the local cache — the cap-hit strip surfaces
 * within one tick of the spent ratio crossing the threshold rather
 * than waiting for the 5 s stale + window focus.
 *
 * MT-305: ``nextResetAt`` exposes the daily ranked-jobs reset boundary
 * so consumers can render a gain-frame "tomorrow at 06:00" promise
 * instead of a punitive "you've hit your cap" line.
 *
 * The 12 anchor strings + the inline `<UpgradeAnchor>` component live
 * in MT-06's `web/src/lib/upsell-copy.ts` /
 * `web/src/components/upsell/UpgradeAnchor.tsx` and are *consumed* by
 * this hook — never recreated here. See `DisabledIfBelow.tsx` for the
 * input wrapper that mounts an anchor on first interaction.
 */
"use client";

import { useCallback } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { type CurrentUser, type PlanTier, useCurrentUser } from "@/lib/auth";

/** Plan slug — re-exported so component callers can avoid importing
 *  from `auth.ts` for a one-liner type. */
export type Plan = PlanTier;

/** ``base_metric -> remaining`` mirroring the backend
 *  ``caps_remaining`` shape. ``null`` from the wire (= unlimited)
 *  is normalised to ``Infinity`` so callers can compare directly. */
export type CapsMap = Record<string, number>;

/** Strict tier ordering — ``index >=`` is the gate. Matches
 *  ``core/billing/plans.py::PLAN_ORDER`` byte-for-byte. */
const PLAN_ORDER: readonly Plan[] = ["free", "plus", "pro"] as const;

/** Backend session-probe response. Wider than ``CurrentUser`` from
 *  ``auth.ts`` — the auth hook only typed ``plan_tier``; the session
 *  probe additionally exposes ``caps_remaining`` and ``plan_renews_at``
 *  which MT-08 surfaces here without polluting the auth surface. */
type SessionPayload = CurrentUser & {
  plan_renews_at: string | null;
  caps_remaining: Record<string, number | null>;
  /** MT-305: ISO-8601 timestamp at which the daily ranked-jobs window
   *  resets for this user. Optional so older proxies don't crash the
   *  client; falls back to the next 06:00 boundary. */
  daily_window_resets_at?: string | null;
};

const SESSION_KEY = ["auth", "session"] as const;
const SESSION_PATH = "/api/auth/me";

async function fetchSession(): Promise<SessionPayload | null> {
  const res = await fetch(SESSION_PATH, {
    method: "GET",
    cache: "no-store",
    credentials: "include",
  });
  if (res.status === 401 || res.status === 403) return null;
  if (!res.ok) return null;
  return (await res.json()) as SessionPayload;
}

function normaliseCaps(raw: Record<string, number | null> | undefined): CapsMap {
  if (!raw) return {};
  const out: CapsMap = {};
  for (const [k, v] of Object.entries(raw)) {
    out[k] = v === null ? Number.POSITIVE_INFINITY : v;
  }
  return out;
}

/** Compute the next ``HH:00`` boundary at or after ``now``. Default
 *  reset is 06:00 local. Used as the fallback when the backend hasn't
 *  shipped ``daily_window_resets_at`` yet. */
function nextDailyResetFallback(now: Date = new Date(), hour = 6): Date {
  const next = new Date(now);
  next.setHours(hour, 0, 0, 0);
  if (next.getTime() <= now.getTime()) {
    next.setDate(next.getDate() + 1);
  }
  return next;
}

/** The ``usePlan()`` hook — returns the caller's plan, ready-state, a
 *  ``hasFeature(min_plan)`` predicate, a ``capRemaining(metric)`` reader,
 *  ``decrementCap(metric, by?)`` for optimistic local decrement, and
 *  ``nextResetAt`` (always non-null) for the gain-frame copy.
 *
 *  Renders a stable shape on first paint: ``{plan: "free", ready:
 *  false, ...}`` until the proxy resolves, so consumers can pre-render
 *  disabled controls without flicker. ``hasFeature`` is *strict* —
 *  unknown plan slugs in the input collapse to ``free`` order so the
 *  gate fails closed. */
export function usePlan(): {
  plan: Plan;
  ready: boolean;
  hasFeature: (required: Plan) => boolean;
  capRemaining: (metric: string) => number;
  /** MT-105 — Optimistic local decrement. Mutates the
   *  ``caps_remaining`` slice of the cached session payload so the
   *  cap-hit strip can surface within one tick of crossing the
   *  threshold; the next server refetch overwrites the optimistic
   *  value and the strip self-corrects. */
  decrementCap: (metric: string, by?: number) => void;
  /** MT-305 — When the daily ranked-jobs window next resets. Always
   *  non-null; falls back to the next 06:00 boundary when the server
   *  payload is silent. */
  nextResetAt: Date;
} {
  const qc = useQueryClient();
  // Drive the hook off the existing auth query so we share dedup +
  // cache invalidation with `useCurrentUser` (60 s staleTime). The
  // session probe extends the contract; the auth hook's narrow type
  // would lose the new fields, so we re-fetch with a wider response.
  const { user, isLoading } = useCurrentUser();
  const { data, isPending } = useQuery<SessionPayload | null>({
    queryKey: SESSION_KEY,
    queryFn: fetchSession,
    // Only fetch once we've confirmed there's a logged-in user. Saves
    // a redundant request on /login.
    enabled: user !== null,
    // Mirror useCurrentUser: short stale + refetch-on-focus so the
    // post-webhook plan tier surfaces within ~5 s of the LS return
    // redirect (no manual refresh needed).
    staleTime: 5_000,
    gcTime: 5 * 60_000,
    refetchOnWindowFocus: true,
    retry: false,
  });

  const plan: Plan = data?.plan_tier ?? user?.plan_tier ?? "free";
  const ready = !isLoading && !isPending && data !== undefined;
  const caps = normaliseCaps(data?.caps_remaining);

  const hasFeature = (required: Plan): boolean => {
    const a = PLAN_ORDER.indexOf(plan);
    const r = PLAN_ORDER.indexOf(required);
    if (a < 0 || r < 0) return false;
    return a >= r;
  };

  // Unknown metrics → Infinity so callers default to "no cap" without
  // an explicit `?? Infinity` at every call site. The backend reports
  // the canonical set (`/auth/session::_SESSION_CAP_METRICS`).
  const capRemaining = (metric: string): number =>
    caps[metric] ?? Number.POSITIVE_INFINITY;

  const decrementCap = useCallback(
    (metric: string, by = 1) => {
      qc.setQueryData<SessionPayload | null>(SESSION_KEY, (prev) => {
        if (!prev) return prev;
        const current = prev.caps_remaining?.[metric];
        if (current == null) return prev;
        if (!Number.isFinite(current)) return prev;
        const next = Math.max(0, current - by);
        return {
          ...prev,
          caps_remaining: { ...prev.caps_remaining, [metric]: next },
        };
      });
    },
    [qc],
  );

  const resetRaw = data?.daily_window_resets_at;
  const resetMs = resetRaw ? Date.parse(resetRaw) : NaN;
  const nextResetAt = Number.isFinite(resetMs)
    ? new Date(resetMs)
    : nextDailyResetFallback();

  return { plan, ready, hasFeature, capRemaining, decrementCap, nextResetAt };
}

export { PLAN_ORDER };
