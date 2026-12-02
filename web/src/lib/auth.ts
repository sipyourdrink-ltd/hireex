/* Frontend auth surface helpers (MT-05).
 *
 * The backend (MT-02) owns the cookie. This module only reads
 * `/api/auth/me` for freshness (a tiny Next route handler proxies the
 * request to the backend `GET /auth/session`) and POSTs `/api/auth/logout`
 * to expire the cookie. No GoTrue access token is ever materialised in
 * the browser — the HttpOnly cookie is the single source of truth.
 *
 * The MT-05 ticket sketches an SWR hook; HireEx's `coding_rules.md`
 * mandates TanStack Query 5 for remote state, so this implementation
 * uses `useQuery` with the same semantics (60 s dedup, no
 * revalidate-on-focus). Functionally equivalent.
 */
"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useCallback } from "react";

/** Plan slugs wired through MT-08. v0 always reads "free" until that
 *  ticket lands. Exported for the `/account` page badge. */
export type PlanTier = "free" | "plus" | "pro";

export type CurrentUser = {
  user_id: string;
  email: string;
  plan_tier: PlanTier;
  /** MT-09: present when the user has at least one Lemon Squeezy customer
   *  record on file. Drives whether `/account` shows the "Manage billing"
   *  portal button. Optional so older clients/proxies don't trip the type. */
  has_billing_customer?: boolean;
  /** MT-16: pre-paid wallet, in USD-cents. Drives the header pill and
   *  the model picker affordability gate without a second roundtrip. */
  wallet_balance_cents?: number;
  /** MT-16: subscription-included monthly credit, in USD-cents. The
   *  picker decrements monthly_credit first, then wallet. */
  monthly_credit_cents?: number;
  /** MT-16 amendment 2026-04-25-b: Plus → Pro tasters allowance left
   *  in the current billing cycle. `null` for Free / Pro users (no
   *  cap applies). */
  pro_taster_remaining?: number | null;
  /** MT-19: drives the "Admin" link in the user menu. */
  is_admin?: boolean;
  /** MT-19: hides the destructive admin actions when the user is
   *  admin-but-not-ultra. */
  is_ultra_admin?: boolean;
  /** MT-43: non-null when an ultra-admin is currently impersonating this
   *  user; the value is the impersonated user's email. */
  impersonated_as?: string | null;
  /** MT-524: dunning grace breadcrumb. ISO-8601 timestamp set by the
   *  Lemon Squeezy ``subscription_payment_failed`` webhook; cleared by
   *  ``subscription_payment_success``. Non-null ⇒ surface the
   *  PaymentGraceBanner with the impending downgrade date. */
  payment_grace_until?: string | null;
  /** MT-51: paid addon flags. `nerd_pack` unlocks read-only views of
   *  the engineering surfaces (Ingest, Scoring details, Agent) for the
   *  curious technical user. Admins implicitly bypass; absent on
   *  pre-MT-51 sessions and treated as all-false. */
  entitlements?: {
    nerd_pack?: boolean;
    nerd_pack_expires?: string | null;
  };
};

const ME_KEY = ["auth", "me"] as const;
const ME_PATH = "/api/auth/me";

async function fetchCurrentUser(): Promise<CurrentUser | null> {
  const res = await fetch(ME_PATH, {
    method: "GET",
    cache: "no-store",
    credentials: "include",
  });
  if (res.status === 401 || res.status === 403) {
    // MT-505: when the backend marks the failure DEFINITIVE
    // (revoked JWT, deleted account, missing email claim) it ships
    // ``x-auth-result: invalid``. Clear the cookie aggressively via
    // the logout proxy so the user lands on /login fresh instead of
    // sitting in a "logged out per backend, cookie still present per
    // browser" zombie state. Transient probes (no marker) leave the
    // cookie alone; the next nav re-asks the backend.
    if (res.headers.get("x-auth-result") === "invalid") {
      try {
        await fetch("/api/auth/logout", {
          method: "POST",
          cache: "no-store",
          credentials: "include",
        });
      } catch {
        /* best-effort — cookie clear happens via /login redirect anyway */
      }
    }
    return null;
  }
  if (!res.ok) return null;
  return (await res.json()) as CurrentUser;
}

/** Returns the currently authenticated user, or `null` while loading or
 *  when the session cookie is missing/expired. The middleware enforces
 *  unauth → /login, so inside `(main)` this hook should rarely return
 *  null after first paint. */
export function useCurrentUser(): {
  user: CurrentUser | null;
  isLoading: boolean;
  refresh: () => void;
} {
  const { data, isPending, refetch } = useQuery<CurrentUser | null>({
    queryKey: ME_KEY,
    queryFn: fetchCurrentUser,
    // MT-206: 5 s staleTime + refetchOnWindowFocus thrashed the auth
    // surface (every alt-tab back fired /api/auth/me → backend
    // /auth/session → user_sessions lookup). The plan-tier flip after
    // a Lemon Squeezy redirect is now driven by an explicit
    // `qc.invalidateQueries({ queryKey: ME_KEY })` from the billing
    // success route + a Lemon-Squeezy webhook channel, so we no longer
    // need a global focus refetch to absorb the upgrade race. Lifting
    // staleTime to 60 s + dropping focus refetch caps `/api/auth/me`
    // RPS to roughly one per minute per active tab, instead of one per
    // focus event.
    staleTime: 60_000,
    gcTime: 5 * 60_000,
    refetchOnWindowFocus: false,
    retry: false,
  });
  return {
    user: data ?? null,
    isLoading: isPending,
    refresh: () => {
      refetch().catch(() => {});
    },
  };
}

/** Hook returning a stable `signOut()` callback. POSTs the proxy
 *  `/api/auth/logout` (which forwards to backend `/auth/logout`),
 *  invalidates the SWR-equivalent cache, and routes to `/login`. The
 *  cache invalidation runs even on a backend failure: the cookie is
 *  what matters server-side, and a stale cached "me" value would only
 *  flicker the user-menu for one render. */
export function useSignOut(): () => Promise<void> {
  const router = useRouter();
  const qc = useQueryClient();

  return useCallback(async () => {
    try {
      await fetch("/api/auth/logout", {
        method: "POST",
        cache: "no-store",
        credentials: "include",
      });
    } catch {
      /* Defence in depth: even if the POST fails, scrub the local
       *  cache and bounce to /login. The middleware will re-check
       *  the cookie on the next protected nav. */
    }
    // MT-534: scrub every onboarding / draft slot from localStorage on
    // signout. Without this a shared kiosk can read user A's profile
    // draft (name, summary, target roles, salary) by inspecting
    // localStorage in DevTools after the next user logs in. The slot
    // is keyed by user_id so a clean read on the next login is
    // sufficient — the wipe just denies the offline inspection vector.
    try {
      if (typeof window !== "undefined") {
        const toRemove: string[] = [];
        for (let i = 0; i < window.localStorage.length; i += 1) {
          const key = window.localStorage.key(i);
          if (!key) continue;
          if (
            key.startsWith("hireex.onboarding.") ||
            key.startsWith("hireex.draft.")
          ) {
            toRemove.push(key);
          }
        }
        for (const key of toRemove) window.localStorage.removeItem(key);
      }
    } catch {
      /* localStorage quota / disabled — non-fatal. */
    }
    qc.setQueryData(ME_KEY, null);
    await qc.invalidateQueries({ queryKey: ME_KEY });
    router.replace("/login");
  }, [qc, router]);
}

export const AUTH_ME_QUERY_KEY = ME_KEY;


// ---------------------------------------------------------------------------
// MT-615 — locale-aware ?next= guard.
// ---------------------------------------------------------------------------


/** Whitelist of marketing / auth surfaces a ``?next=`` parameter is
 *  allowed to point at. Anything else falls back to ``/pricing`` so a
 *  malicious paste cannot redirect the user off the site or onto a
 *  half-built locale slug. */
const _SAFE_NEXT_PATHS: ReadonlySet<string> = new Set([
  "/",
  "/pricing",
  "/login",
  "/onboarding",
  "/triage",
  "/account",
]);

/** Shipped locales — MT-615 uses this to preserve the locale prefix
 *  on a checkout / login round-trip. Mirrors ``i18n/config.ts``.
 *  MT-237 follow-up: ES/PL dropped from the shipped set. */
const _SHIPPED_LOCALES: ReadonlySet<string> = new Set([
  "en", "ru", "he",
]);


/** Build a safe ``?next=`` value for an auth round-trip.
 *
 *  Preserves the locale prefix when the caller is on a non-default
 *  locale (e.g. ``/he/pricing``) so the post-login redirect lands on
 *  the same locale slug instead of dropping the user back on the
 *  English variant. Anything outside ``_SAFE_NEXT_PATHS`` collapses
 *  to ``/pricing`` — keeps a hostile paste from redirecting the user
 *  off-site or onto an unsupported locale.
 */
export function safeLocaleNext(locale: string, path: string): string {
  // Reject anything that isn't a literal absolute path.
  if (!path.startsWith("/")) return "/pricing";
  // Locale-prefix passthrough: ``/he/pricing`` → keep ``he`` if shipped,
  // else fall back to the bare path.
  const segments = path.split("/").filter(Boolean);
  let bare = path;
  let prefix: string | null = null;
  if (segments.length > 0 && _SHIPPED_LOCALES.has(segments[0])) {
    prefix = segments[0];
    bare = "/" + segments.slice(1).join("/");
    if (bare === "/") bare = "/";
  }
  // Validate the bare path against the allow-list.
  if (!_SAFE_NEXT_PATHS.has(bare || "/")) return "/pricing";
  // Re-attach the prefix only when the caller's current locale matches
  // the resolved prefix; otherwise default-locale visitors stay on the
  // default surface.
  if (prefix && _SHIPPED_LOCALES.has(locale) && prefix === locale) {
    return `/${prefix}${bare === "/" ? "" : bare}`;
  }
  if (_SHIPPED_LOCALES.has(locale) && locale !== "en") {
    return `/${locale}${bare === "/" ? "" : bare}`;
  }
  return bare;
}
