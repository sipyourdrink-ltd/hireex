/* MT-51 + MT-108 + MT-335 — Lazy-User UI v1: entitlement reader.
 *
 * Engineering surfaces (Ingest, Scoring details, Process, Agent) live
 * behind three entitlements:
 *   - `admin` — full read+write on every surface.
 *   - `nerd_pack` — admin OR paid addon, view access to engine room.
 *   - `engine_room_writes` (MT-335) — admin only. Mutations on global
 *     pipeline state (prompts, source toggles, proc lifecycle). Nerd
 *     Pack subscribers explicitly fail this gate so the operator's
 *     "look but don't touch" doctrine is enforceable end-to-end.
 *
 * MT-108: ``nerd_pack`` honours ``entitlements.nerd_pack_expires``. The
 * cached boolean from ``/auth/me`` is server-truth at probe time, but
 * the client must clip it locally the moment the wall-clock crosses
 * the expiry — otherwise the user keeps seeing paid-feature axes for
 * up to 60 s after their subscription lapsed (cache stale-window). We
 * also schedule a one-shot ``invalidateQueries`` at expiry + 1 s so
 * the server-side flip is reflected without a tab-focus event.
 *
 * Regular users see no `admin` or `nerd_pack` flag and never encounter
 * the pipeline-mechanics surface. Hook returns `false` for unknown
 * entitlement names so consumers fail closed.
 */
"use client";

import { useEffect, useMemo } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { AUTH_ME_QUERY_KEY, useCurrentUser } from "@/lib/auth";

export type EntitlementName = "admin" | "nerd_pack" | "engine_room_writes";

/** Read one named entitlement. Returns `false` while the session probe
 *  is still loading or unauthenticated, so consumers default to the
 *  hidden/locked state during the first paint. */
export function useEntitlement(name: EntitlementName): boolean {
  const { user } = useCurrentUser();
  const qc = useQueryClient();

  const { granted, expiryMs } = useMemo<{
    granted: boolean;
    expiryMs: number | null;
  }>(() => {
    if (!user) return { granted: false, expiryMs: null };
    const isAdmin = Boolean(user.is_admin || user.is_ultra_admin);
    if (name === "admin") return { granted: isAdmin, expiryMs: null };
    // MT-335: writes against global engine-room state require admin.
    // Nerd Pack subscribers see the surface (via `nerd_pack`) but
    // cannot mutate.
    if (name === "engine_room_writes")
      return { granted: isAdmin, expiryMs: null };
    if (name === "nerd_pack") {
      if (isAdmin) return { granted: true, expiryMs: null };
      const flag = Boolean(user.entitlements?.nerd_pack);
      if (!flag) return { granted: false, expiryMs: null };
      // MT-108: clip locally if the expiry is in the past.
      const expRaw = user.entitlements?.nerd_pack_expires ?? null;
      const expMs = expRaw ? Date.parse(expRaw) : NaN;
      if (Number.isFinite(expMs)) {
        if (expMs <= Date.now())
          return { granted: false, expiryMs: null };
        return { granted: true, expiryMs: expMs };
      }
      return { granted: true, expiryMs: null };
    }
    return { granted: false, expiryMs: null };
  }, [user, name]);

  // One-shot invalidate at expiry. If the entitlement is currently
  // granted with a future expiry, schedule a refetch one second past
  // the boundary so the server-side flip is reflected without a
  // manual refresh. Cleanup on unmount keeps a single pending timer.
  useEffect(() => {
    if (!granted || expiryMs == null) return;
    if (typeof window === "undefined") return;
    const delay = Math.max(0, expiryMs - Date.now()) + 1_000;
    const handle = window.setTimeout(() => {
      qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY }).catch(() => {});
      qc.invalidateQueries({ queryKey: ["auth", "session"] }).catch(() => {});
    }, delay);
    return () => window.clearTimeout(handle);
  }, [granted, expiryMs, qc]);

  return granted;
}
