/* MT-109 — Lightweight client-side analytics emitter.
 *
 * Single in-house emitter for UX events on the daily-shortlist surfaces
 * (apply / skip / drawer-open / cap-hit / upgrade-click). The
 * implementation is deliberately thin so we can swap it out for
 * PostHog / Amplitude later without touching every call site.
 *
 * Wire policy:
 *   1. Always log to ``console.debug`` so devs can read the stream
 *      while iterating without a backend round trip.
 *   2. Best-effort POST to ``/api/_telemetry/click`` — fire-and-forget
 *      via ``fetch`` (with ``keepalive`` so the request survives a
 *      navigation away from the page) or ``navigator.sendBeacon`` when
 *      available. Failures are swallowed: the emitter must never
 *      block the UX it is observing.
 *   3. ``track()`` is a no-op when called during SSR (``window``
 *      missing) so server components can import it without guard
 *      noise.
 *
 * PII / payload rules:
 *   - ``props`` is allow-listed by the discriminated-union types
 *     below; the call sites compose the props from job ids, scores
 *     and enums only. No role titles, company names, or free-form
 *     reasoning ever ship.
 *   - The endpoint is intentionally namespaced ``_telemetry`` so a
 *     CDN / WAF rule can rate-limit it without colliding with the
 *     primary API surface.
 */
"use client";

import type { Plan } from "@/lib/plan";
import type { TierKey } from "@/components/hireex/tier-ring";

/** Origin of an Apply / Skip click, used for funnel attribution. */
export type ActionSource = "row" | "drawer" | "bulk" | "context_menu" | "swipe" | "card";

/** Why the drawer is opening — disambiguates URL hydration vs user
 *  intent so DAU charts don't double-count refresh-on-?job= sessions. */
export type DrawerOpenReason =
  | "row_click"
  | "url_param"
  | "dup_link"
  | "j_k_nav"
  | "why_button";

/** Discriminated union of every event the UX surfaces emit. Adding a
 *  new event = a new arm here so the contract stays auditable. */
export type UxEvent =
  | {
      name: "apply_click";
      props: {
        source: ActionSource;
        jobId: number;
        score: number;
        tier: TierKey;
      };
    }
  | {
      name: "skip_click";
      props: { source: ActionSource; jobId: number; score: number };
    }
  | {
      name: "drawer_open";
      props: { jobId: number; openedFrom: DrawerOpenReason };
    }
  | {
      name: "rescore_request";
      props: { ids: readonly number[]; source: "bulk" | "palette" };
    }
  | {
      name: "cap_hit_strip_view";
      props: { metric: string; suggestedPlan: Plan };
    }
  | {
      name: "cap_hit_cta_click";
      props: { metric: string; targetPlan: Plan };
    }
  | {
      // MT-925 — `nerd_chip` mounts sell the Nerd Pack add-on, not Plus.
      // ``targetPlan`` accepts the addon slug so the funnel can split
      // chip-driven Nerd Pack conversions from tier upgrades; ``source``
      // carries the chip mount (drawer / ring_hover / badge_hover) so
      // we can A/B which surface drives best CTR.
      name: "upgrade_click";
      props: {
        from: "account" | "anchor" | "drawer_lock" | "nerd_chip";
        targetPlan: Plan | "nerd_pack";
        source?: string;
      };
    }
  | {
      // MT-349 — Post-PWA-install push permission funnel.
      // outcome:
      //   `shown`     — toast surfaced (top of funnel)
      //   `granted`   — user tapped CTA + browser granted
      //   `denied`    — user tapped CTA + browser denied
      //   `default`   — user closed browser picker without choosing
      //   `dismissed` — user tapped "Not now" (or we treated default as such)
      name: "push_permission";
      props: {
        source: "post_install_toast";
        outcome: "shown" | "granted" | "denied" | "default" | "dismissed";
      };
    }
  | {
      // MT-926 Lever 4 — Match Index pill first impression.
      name: "match_index_pill_view";
      props: { value: number; plan: Plan };
    }
  | {
      // MT-926 Lever 5 — post-apply upsell anchor first impression.
      name: "post_apply_anchor_view";
      props?: Record<string, never>;
    }
  | {
      // MT-921 — Pipeline 429 rate-limit toast shown; used to attribute
      // funnel conversions from the upgrade CTA on the toast.
      name: "pipeline_429_toast_view";
      props: { plan: Plan };
    };

/** POST endpoint — colocated with the Next route so a future hop to a
 *  dedicated telemetry sink only changes one constant. */
const TELEMETRY_PATH = "/api/_telemetry/click";

/** Whether telemetry is enabled at runtime. The default-on posture is
 *  fine because the events carry no PII; the opt-out hook is for
 *  privacy-banner integrations that land later. */
function isEnabled(): boolean {
  if (typeof window === "undefined") return false;
  // Always-on in v1; honour the env flag if it's explicitly disabled.
  return process.env.NEXT_PUBLIC_TELEMETRY_ENABLED !== "false";
}

/** Best-effort transport. Prefers ``sendBeacon`` because it survives
 *  navigation (e.g. an upgrade_click that immediately redirects to LS).
 *  Falls back to ``fetch keepalive`` so the request can complete after
 *  the page unloads. Errors are swallowed deliberately. */
function send(payload: string): void {
  try {
    if (typeof navigator !== "undefined" && typeof navigator.sendBeacon === "function") {
      const blob = new Blob([payload], { type: "application/json" });
      const ok = navigator.sendBeacon(TELEMETRY_PATH, blob);
      if (ok) return;
    }
    void fetch(TELEMETRY_PATH, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: payload,
      keepalive: true,
      credentials: "include",
    }).catch(() => {});
  } catch {
    /* swallow — telemetry must never break the app */
  }
}

/** Emit a UX event. Safe to call from event handlers, effects and
 *  optimistic mutation onSuccess callbacks. */
export function track(event: UxEvent): void {
  if (!isEnabled()) return;
  const envelope = {
    name: event.name,
    props: event.props,
    ts: Date.now(),
    ua: typeof navigator !== "undefined" ? navigator.userAgent : "",
    path: typeof window !== "undefined" ? window.location.pathname : "",
  };
  // Console echo so devs can verify wire-up without spelunking the
  // network panel; gated on `debug` so prod noise stays low.
  if (typeof console !== "undefined") {
    // eslint-disable-next-line no-console -- intentional dev echo
    console.debug("[ux]", event.name, event.props);
  }
  let payload = "";
  try {
    payload = JSON.stringify(envelope);
  } catch {
    return;
  }
  send(payload);
}
