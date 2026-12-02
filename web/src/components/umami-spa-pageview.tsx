"use client";

/**
 * UmamiSpaPageview — fires a ``pageview-spa`` event on every Next.js
 * client-side navigation. The Umami auto-tracker bound by
 * ``script.js`` only sees full document loads; this fills the gap so
 * the app shell at app.hireex.ai is no longer invisible to the funnel
 * (the 2026-05-08 audit logged 2 sessions / 0 pageviews — exactly
 * because of this missing instrumentation).
 *
 * What we send:
 *   * path — the pathname only, WITHOUT query params. Query params on
 *     this app can carry PII (?email=, ?token=, ?invite=), so we
 *     deliberately strip them.
 *   * locale — the leading locale segment of the path, if any
 *     (en/ru/he). Lets us split the funnel by language without
 *     posting the full URL.
 *
 * Mounted under ``[locale]/layout.tsx`` so it lives for the lifetime
 * of an app session. The ``useEffect`` on ``[pathname,
 * searchParams]`` is the canonical Next.js App Router pattern for
 * route-change side effects.
 */

import { usePathname, useSearchParams } from "next/navigation";
import { useEffect, useRef } from "react";

import { pageview, track, UmamiEvent, isUmamiDisabled } from "@/lib/umami-events";

/** Strip the leading locale prefix off the pathname so the
 *  ``locale`` prop carries it separately. Keeps the path enum bounded
 *  to a small set of templates. */
function splitLocale(pathname: string | null): {
  locale: string;
  path: string;
} {
  if (!pathname) return { locale: "en", path: "/" };
  const m = pathname.match(/^\/(en|ru|he)(\/.*)?$/);
  if (m) {
    return { locale: m[1], path: m[2] ?? "/" };
  }
  return { locale: "en", path: pathname };
}

export function UmamiSpaPageview(): null {
  const pathname = usePathname();
  // ``useSearchParams`` triggers a re-render on query changes too —
  // we don't include the query in the event but we DO want to fire on
  // queryless route changes (e.g. ?tab=apply → ?tab=skip), which the
  // auto-tracker would also miss.
  const searchParams = useSearchParams();
  const lastFiredRef = useRef<string | null>(null);

  useEffect(() => {
    if (typeof window === "undefined") return;
    if (isUmamiDisabled()) return;

    // Build a stable de-dupe key — pathname + the keys of the search
    // params (NOT values, to avoid logging PII even via the dedupe
    // cache). If the same combination already fired we skip; this
    // suppresses the React-strict-mode double-fire and the
    // ``useSearchParams`` re-render storm during hydration.
    const queryKey = searchParams ? Array.from(searchParams.keys()).sort().join(",") : "";
    const fireKey = `${pathname ?? ""}::${queryKey}`;
    if (lastFiredRef.current === fireKey) return;
    lastFiredRef.current = fireKey;

    const { locale, path } = splitLocale(pathname);
    // Fire a real pageview (no event name → Umami's pageview path), with
    // an explicit, query-free URL so PII never lands in the funnel.
    pageview({ url: path, referrer: typeof document !== "undefined" ? document.referrer : "" });
    // Keep the legacy custom event as well so the locale dimension and
    // the existing dashboards that filter on ``pageview-spa`` keep
    // working — pageviews and events live on different tables in Umami.
    track(UmamiEvent.PageviewSpa, { path, locale });
  }, [pathname, searchParams]);

  return null;
}
