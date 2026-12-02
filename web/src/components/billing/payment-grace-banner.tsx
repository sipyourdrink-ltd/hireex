/* MT-524 — payment grace breadcrumb banner.
 *
 * Renders only when ``users.payment_grace_until`` is in the future. The
 * Lemon Squeezy ``subscription_payment_failed`` webhook stamps the
 * column to ``now() + 7d``; LS retries the charge ~4× in that window
 * and either fires ``subscription_payment_success`` (clears the column)
 * or ``subscription_expired`` (drops the user to Free). Until either
 * lands the user keeps paid features but had ZERO UI breadcrumb in v1.
 *
 * Visual:
 *   - Amber palette (parity with ImpersonationBanner) — chosen because
 *     the user is in a recoverable state, not a destructive one.
 *   - role="alert" + aria-live="polite" so screen readers announce the
 *     payment failure once without preempting other speech.
 *   - Sticky directly below ImpersonationBanner so impersonating a user
 *     in grace shows BOTH banners stacked, not one masking the other.
 *
 * Unmounts entirely outside the grace window so the DOM has nothing to
 * paint on the steady-state happy path.
 */
"use client";

import { useCurrentUser } from "@/lib/auth";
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

  if (!retryLabel) return null;

  const message = (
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
  );

  return (
    <div
      role="alert"
      aria-live="polite"
      data-banner="payment-grace"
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
