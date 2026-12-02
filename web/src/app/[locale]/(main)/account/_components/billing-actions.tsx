/* MT-09: Billing actions row on /account.
 *
 * Three buttons, gated by the caller's current plan:
 *   - "Upgrade to Plus"          — visible while plan === "free".
 *   - "Upgrade to Pro"           — visible while plan !== "pro".
 *   - "Manage plan or cancel"    — visible for every paying user
 *                                  (plan !== "free"); hidden for free.
 *
 * Each button POSTs the matching `/billing/*` endpoint via the
 * Next.js proxy and `window.location.assign`s the returned URL. The
 * proxy strips the cookie down to the backend session — no LS keys
 * touch the browser.
 *
 * MT-322: the cancel path is no longer hidden behind
 * `hasBillingCustomer`. Industry-baseline + DSA-aligned consumer
 * protection both require "cancel as easy as sign-up"; the previous
 * gate could leave a paying subscriber with zero in-app cancel
 * affordance whenever the LS `customer_created` webhook lost a race
 * with `subscription_created`. The button now renders for every
 * non-free user, the label contains "cancel" so it is searchable,
 * and the click handler degrades to a support mailto toast (address
 * from `NEXT_PUBLIC_SUPPORT_EMAIL`) when the backend reports the LS
 * customer is missing.
 *
 * MT-338 (cross-ref / dedupe): UXR-6 surfaced the same Nerd Pack 404
 * defect that UXR-5 filed as MT-325. The broken link lived in
 * `nerd-pack-gate.tsx` (`/billing?addon=nerd-pack` → 404), not here.
 * The /account "Add Nerd Pack" button below already POSTs
 * `/api/billing/checkout` via `go("nerd_pack")` and never carried the
 * 404'd href. Both tickets dedupe to the single edit in
 * `nerd-pack-gate.tsx` (re-target → `/pricing?addon=nerd-pack`).
 *
 * `coding_rules.md`: TanStack Query for remote state is overkill for
 * a one-shot mutation, so this uses fetch + local `busy` state. Toast
 * surfaces upstream failures so users aren't stuck on a silent click. */
"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { AUTH_ME_QUERY_KEY, type PlanTier } from "@/lib/auth";
import {
  resolveCheckoutErrorKey,
  TRANSPORT_STATUS,
} from "@/lib/billing/checkout-errors";

type BillingTarget = "plus" | "pro" | "nerd_pack" | "portal";

type Props = {
  plan: PlanTier;
  /** MT-322: kept on the public interface so callers don't break, but
   *  no longer gates the portal button — every paying user must have a
   *  reachable cancel path. The flag still flows in for analytics /
   *  future surface tweaks. */
  hasBillingCustomer?: boolean;
  /** MT-51: when true, the user already paid for the addon — hide the
   *  "Add Nerd Pack" button. */
  hasNerdPack?: boolean;
};

/** MT-322: surfaced when /billing/portal can't find an LS customer
 *  record. The frontend swaps the toast to a clickable mailto so the
 *  user has a reachable cancel path even when the webhook lost a
 *  race. Empty when ``NEXT_PUBLIC_SUPPORT_EMAIL`` is unset; the toast
 *  then omits the mailto action. */
const SUPPORT_EMAIL = process.env.NEXT_PUBLIC_SUPPORT_EMAIL?.trim() ?? "";
const CANCEL_MAILTO = SUPPORT_EMAIL
  ? `mailto:${SUPPORT_EMAIL}?subject=Cancel%20my%20HireEx%20subscription`
  : "";

class NoCustomerError extends Error {
  constructor() {
    super("no_billing_customer");
    this.name = "NoCustomerError";
  }
}

/** MT-924: structured failure carrier — surfaces ``status`` + raw
 *  ``detail`` to the click handler so the toast resolver can map onto
 *  a localised i18n key without leaking the operator-language detail. */
class CheckoutError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string | undefined,
  ) {
    super(detail ?? `HTTP ${status}`);
    this.name = "CheckoutError";
  }
}

async function postBilling(target: BillingTarget): Promise<string> {
  const path = target === "portal" ? "/api/billing/portal" : "/api/billing/checkout";
  const body =
    target === "portal" ? {} : { plan_or_topup: target };
  const res = await fetch(path, {
    method: "POST",
    cache: "no-store",
    credentials: "include",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    let detail: string | undefined;
    try {
      const json = (await res.json()) as { detail?: string };
      detail = json.detail;
    } catch {
      // Non-JSON error — fall through to the status-code-only message.
    }
    // MT-322: treat 404 / "no_billing_customer" as a recoverable
    // signal so the click handler can degrade to a mailto: toast.
    if (
      target === "portal" &&
      (res.status === 404 || detail === "no_billing_customer")
    ) {
      throw new NoCustomerError();
    }
    throw new CheckoutError(res.status, detail);
  }
  const json = (await res.json()) as { url: string };
  return json.url;
}

export function BillingActions({ plan, hasNerdPack }: Props) {
  const [busy, setBusy] = useState<BillingTarget | null>(null);
  const qc = useQueryClient();
  const searchParams = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  // MT-924: localised checkout error toasts (mirrors /pricing surface).
  const tCheckout = useTranslations("app.pricing.checkout");

  // MT-920: detect the Lemon Squeezy redirect back from a successful
  // checkout and immediately flush the stale auth + wallet caches.
  // Without this the 60s staleTime in useCurrentUser means the plan
  // badge stays "Free" for up to a minute after payment.
  useEffect(() => {
    if (searchParams.get("upgrade") !== "success") return;
    void qc.invalidateQueries({ queryKey: AUTH_ME_QUERY_KEY });
    void qc.invalidateQueries({ queryKey: ["auth", "session"] });
    void qc.invalidateQueries({ queryKey: ["wallet", "v1"] });
    toast.success("You're on Plus — welcome.");
    router.replace(pathname);
  }, [searchParams, qc, router, pathname]);

  async function go(target: BillingTarget) {
    if (busy) return;
    setBusy(target);
    try {
      const url = await postBilling(target);
      window.location.assign(url);
    } catch (err) {
      // MT-322: degrade the portal click to a mailto when the backend
      // reports no LS customer (webhook race / pre-checkout cancel).
      // The user always has a reachable cancel path inside the app.
      if (err instanceof NoCustomerError) {
        if (CANCEL_MAILTO) {
          toast.error("No billing account on file. Cancel by emailing support.", {
            action: {
              label: "Email support",
              onClick: () => window.location.assign(CANCEL_MAILTO),
            },
          });
        } else {
          toast.error("No billing account on file. Contact the operator of this deployment to cancel.");
        }
      } else if (err instanceof CheckoutError) {
        // MT-924: status-mapped i18n key. Raw upstream detail goes to
        // the console for ops; never user-visible.
        // eslint-disable-next-line no-console -- ops-only signal
        console.warn(
          `[billing] upstream ${err.status} target=${target}`,
          err.detail ?? "(no-detail)",
        );
        toast.error(
          tCheckout(`errors.${resolveCheckoutErrorKey(err.status, err.detail)}`),
        );
      } else {
        // MT-924: transport / unknown — collapse to the network key.
        // eslint-disable-next-line no-console -- ops-only signal
        console.warn("[billing] transport error", err);
        toast.error(
          tCheckout(`errors.${resolveCheckoutErrorKey(TRANSPORT_STATUS)}`),
        );
      }
      setBusy(null);
    }
  }

  const showUpgradePlus = plan === "free";
  const showUpgradePro = plan !== "pro";
  // MT-51: Nerd Pack is paid-only (free users can't buy the addon
  // alone — they upgrade to Plus or Pro first); hide once owned.
  const showNerdPack = plan !== "free" && !hasNerdPack;
  // MT-322: every paying user gets a cancel-affordance, regardless of
  // whether `hasBillingCustomer` resolved in time. The label contains
  // the word "cancel" so users searching for that verb find it.
  const showManagePlan = plan !== "free";

  return (
    <div className="flex flex-wrap items-center gap-2">
      {showUpgradePlus && (
        <Button
          variant="default"
          size="touch"
          onClick={() => go("plus")}
          disabled={busy !== null}
          aria-label="Upgrade to Plus"
        >
          {busy === "plus" ? "Opening…" : "Upgrade to Plus"}
        </Button>
      )}
      {showUpgradePro && (
        <Button
          variant="default"
          size="touch"
          onClick={() => go("pro")}
          disabled={busy !== null}
          aria-label="Upgrade to Pro"
        >
          {busy === "pro" ? "Opening…" : "Upgrade to Pro"}
        </Button>
      )}
      {showNerdPack && (
        <Button
          variant="outline"
          size="touch"
          onClick={() => go("nerd_pack")}
          disabled={busy !== null}
          aria-label="Add Nerd Pack — peek under the hood"
          title="Read-only access to the engineering surfaces (ingest, scoring, agent runs)."
        >
          {busy === "nerd_pack" ? "Opening…" : "Add Nerd Pack — $1.99/mo"}
        </Button>
      )}
      {showManagePlan && (
        <Button
          variant="outline"
          size="touch"
          onClick={() => go("portal")}
          disabled={busy !== null}
          aria-label="Manage plan or cancel subscription"
          title="Update your card, change plan, or cancel — all in the Lemon Squeezy customer portal."
        >
          {busy === "portal" ? "Opening…" : "Manage plan or cancel"}
        </Button>
      )}
    </div>
  );
}
