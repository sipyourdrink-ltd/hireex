/* MT-524 — payment grace breadcrumb banner.
 *
 * Renders only when ``users.payment_grace_until`` is in the future. The
 * Lemon Squeezy ``subscription_payment_failed`` webhook stamps the
 * column to ``now() + 7d``; LS retries the charge ~4× in that window
 * and either fires ``subscription_payment_success`` (clears the column)
 * or ``subscription_expired`` (drops the user to Free). Until either
 * lands the user keeps paid features but had ZERO UI breadcrumb in v1.
 *
 * MT-888 — extended with the wallet-empty surface.
 *
 *   The original banner was dunning-only. A Plus / Pro user who burns
 *   their monthly credit + wallet balance to zero mid-batch hits
 *   ``InsufficientFunds`` per row in the scoring flow, and pre-MT-888
 *   the only side effect was a generic "scoring failed" toast. The
 *   extended banner gates a second variant on
 *   ``isWalletEmptyForPaid(plan, wallet, monthlyCredit)`` and surfaces
 *   a prominent "Top up to keep going" CTA pointing at /wallet. The
 *   payment-grace branch wins when both gates trip simultaneously
 *   (a failed renewal usually drains credit too, so the dunning copy
 *   is the more actionable surface for the operator).
 *
 * Visual:
 *   - Amber palette (parity with ImpersonationBanner) — chosen because
 *     the user is in a recoverable state, not a destructive one.
 *   - role="alert" + aria-live="polite" so screen readers announce the
 *     payment failure once without preempting other speech.
 *   - Sticky directly below ImpersonationBanner so impersonating a user
 *     in grace shows BOTH banners stacked, not one masking the other.
 *
 * Unmounts entirely when neither gate trips so the DOM has nothing to
 * paint on the steady-state happy path.
 */
"use client";

import { useCurrentUser } from "@/lib/auth";
import { isWalletEmptyForPaid } from "@/lib/billing/wallet-state";
import { cn } from "@/lib/utils";

function formatRetryDate(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return null;
  if (ts <= Date.now()) return null;
  return new Date(ts).toLocaleDateString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

export function PaymentGraceBanner() {
  const { user } = useCurrentUser();
  const retryLabel = formatRetryDate(user?.payment_grace_until);

  // MT-888: low-balance gate for paid plans whose wallet + monthly
  // credit have both drained to zero. The helper returns false for
  // Free users so the banner stays free-plan-quiet.
  const walletEmpty = isWalletEmptyForPaid({
    plan: user?.plan_tier,
    walletCents: user?.wallet_balance_cents,
    monthlyCreditCents: user?.monthly_credit_cents,
  });

  if (!retryLabel && !walletEmpty) return null;

  // MT-888: dunning copy wins when both gates trip — a failed renewal
  // usually drains the wallet too, and the actionable next step is to
  // update the card (which clears both states once LS retries). When
  // only the wallet-empty gate trips, the topup CTA renders.
  const message = retryLabel ? (
    <span>
      Your last payment failed. We&apos;ll retry by {retryLabel}; update
      your card on{" "}
      <a
        href="/account/billing"
        className="underline underline-offset-2 hover:text-amber-700 dark:hover:text-amber-50"
      >
        /account/billing
      </a>{" "}
      to keep your plan active.
    </span>
  ) : (
    <span>
      Wallet is at $0. Top up to keep paid scoring going on{" "}
      <a
        href="/wallet"
        className="underline underline-offset-2 hover:text-amber-700 dark:hover:text-amber-50"
      >
        /wallet
      </a>
      .
    </span>
  );

  return (
    <div
      role="alert"
      aria-live="polite"
      data-banner={retryLabel ? "payment-grace" : "wallet-empty"}
      className={cn(
        // Sticky under <AppHeader /> + ImpersonationBanner stack.
        "sticky top-12 z-30 flex items-center justify-center gap-3",
        "border-b border-amber-300/40 px-4 py-1 text-xs font-medium",
        "bg-amber-100 text-amber-900",
        "dark:border-amber-300/20 dark:bg-amber-900/30 dark:text-amber-100",
      )}
    >
      {message}
    </div>
  );
}
