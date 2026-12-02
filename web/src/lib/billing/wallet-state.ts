/* MT-888 — wallet-state derived flags for the billing surface.
 *
 * Single seam every banner / drawer reads to decide "should I prompt
 * the user to top up?" Pre-MT-888 the components hand-rolled the
 * ``balance + monthly_credit === 0 && plan_tier !== free`` ternary
 * inline; that drifted between the WalletDrawer (read the wallet
 * endpoint) and the layout banner (read /auth/me) on every refactor.
 *
 * The helper mirrors the backend gate
 * :func:`core.billing.wallet.is_wallet_empty_for_paid` so a Plus / Pro
 * user with both monthly_credit AND wallet_balance at zero surfaces
 * the same banner regardless of which surface lit up first. Free
 * plan users are never prompted — paid-tier scoring is plan-gated
 * long before wallet enters the picture.
 *
 * The ``WalletStateInput`` shape mirrors the union of
 * :type:`CurrentUser` (auth) + :type:`WalletGetResponse` (wallet)
 * fields the helper needs; both surfaces emit the same names so the
 * caller can shovel the relevant slice straight in.
 */

/** Plan slugs the backend surfaces on /auth/me + /wallet. */
export type PaidPlan = "plus" | "pro";

/** Inputs the wallet-state gate consumes. All fields are optional so
 *  the helper tolerates older /auth/me payloads (pre-MT-16 cohorts)
 *  defaulting to "not empty" — the drawer's explicit topup CTA stays
 *  reachable without the banner gate firing falsely. */
export interface WalletStateInput {
  /** Plan slug from /auth/me ``plan_tier`` or /wallet (computed). */
  plan?: string | null;
  /** Pre-paid balance in cents from ``users.wallet_balance_cents``. */
  walletCents?: number | null;
  /** Subscription-included monthly credit in cents from
   *  ``users.monthly_credit_cents``. */
  monthlyCreditCents?: number | null;
}

/** True when a paid-plan user has zero spendable cents.
 *
 * Mirrors :func:`core.billing.wallet.is_wallet_empty_for_paid` —
 * Free users always read false (paid scoring is plan-gated, so the
 * topup banner would be a useless yellow rectangle for them); Plus /
 * Pro users with both wallet and monthly_credit at zero light up the
 * "Top up to keep going" CTA.
 */
export function isWalletEmptyForPaid(input: WalletStateInput): boolean {
  const plan = input.plan;
  if (plan !== "plus" && plan !== "pro") return false;
  const wallet = input.walletCents ?? 0;
  if (wallet > 0) return false;
  const monthly = input.monthlyCreditCents ?? 0;
  if (monthly > 0) return false;
  return true;
}
