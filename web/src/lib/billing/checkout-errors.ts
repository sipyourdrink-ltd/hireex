/* MT-924 — checkout error key resolver.
 *
 * Maps an upstream `(status, detail)` tuple onto a user-facing i18n
 * key under ``app.pricing.checkout.errors``. The raw upstream
 * ``detail`` (e.g. "Billing not configured. Run scripts/seed_lemonsqueezy.py.")
 * is operator-language and must NEVER reach the toast — it leaks
 * infra detail and ships English into a localised page.
 *
 * The resolver is the single seam both surfaces use:
 *   • /pricing -> _components/checkout-button.tsx
 *   • /account -> _components/billing-actions.tsx
 *
 * so adding a new branch (e.g. 410 "addon_already_owned") is a
 * one-edit affair.
 *
 * Resolution order:
 *   1. status === 0 (transport)        → ``network``
 *   2. status === 409                  → ``already_on_plan``
 *   3. status >= 500 || 502 || 503     → ``upstream_unavailable``
 *   4. anything else                   → ``unknown``
 *
 * The ``detail`` argument is currently ignored by the resolver — kept
 * on the signature so a future "addon_already_owned" / "country
 * unsupported" branch can branch on detail without breaking callers.
 */

/** ICU keys living under ``app.pricing.checkout.errors``. */
export type CheckoutErrorKey =
  | "upstream_unavailable"
  | "already_on_plan"
  | "network"
  | "unknown";

/** Synthetic status used for fetch-transport failures (offline, DNS,
 *  CORS). The /api/billing/checkout proxy collapses transport errors
 *  to a 502 so this branch is mostly defensive — the calling code
 *  shapes the synthetic 0 when its own ``fetch`` throws. */
export const TRANSPORT_STATUS = 0 as const;

/**
 * Map an upstream HTTP status onto the localised error key.
 *
 * @param status - HTTP status from `/api/billing/checkout`. Pass
 *   ``TRANSPORT_STATUS`` (0) when the browser-side ``fetch`` itself
 *   threw before the proxy could respond.
 * @param _detail - Raw upstream ``detail`` field. Currently unused;
 *   reserved so future detail-driven branches don't break the
 *   signature.
 */
export function resolveCheckoutErrorKey(
  status: number,
  _detail?: string,
): CheckoutErrorKey {
  if (status === TRANSPORT_STATUS) return "network";
  if (status === 409) return "already_on_plan";
  if (status === 502 || status === 503 || status >= 500) {
    return "upstream_unavailable";
  }
  return "unknown";
}
