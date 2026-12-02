/* MT-924 — checkout-error key resolver contract.
 *
 * Pins the status -> i18n-key map so a regression that re-introduces
 * the raw upstream `detail` into the toast is caught at CI time.
 *
 * Background (commit MT-924):
 *   `/api/billing/checkout` 5xx used to bubble the raw FastAPI
 *   `detail` field ("Run scripts/seed_lemonsqueezy.py.") into the
 *   user-facing toast, leaking infra detail and shipping English
 *   into a localised page. The resolver collapses the upstream
 *   `(status, detail)` tuple onto one of four ICU keys under
 *   ``app.pricing.checkout.errors``.
 *
 *   Resolution rules (mirrors `resolveCheckoutErrorKey`):
 *     status === 0          → ``network``
 *     status === 409        → ``already_on_plan``
 *     5xx (incl. 502/503)   → ``upstream_unavailable``
 *     anything else         → ``unknown``
 */
import { describe, expect, it } from "vitest";

import {
  resolveCheckoutErrorKey,
  TRANSPORT_STATUS,
} from "../billing/checkout-errors";


describe("resolveCheckoutErrorKey", () => {
  it("transport failures collapse to `network`", () => {
    expect(resolveCheckoutErrorKey(TRANSPORT_STATUS)).toBe("network");
    expect(resolveCheckoutErrorKey(0)).toBe("network");
  });

  it("503 (billing not configured) maps to `upstream_unavailable`", () => {
    // The exact regression: the raw detail
    // "Billing not configured. Run scripts/seed_lemonsqueezy.py."
    // used to leak verbatim. Now the resolver swallows it and we
    // only see the localised key.
    expect(
      resolveCheckoutErrorKey(
        503,
        "Billing not configured. Run scripts/seed_lemonsqueezy.py.",
      ),
    ).toBe("upstream_unavailable");
  });

  it("502 (Lemon Squeezy unreachable) maps to `upstream_unavailable`", () => {
    expect(
      resolveCheckoutErrorKey(502, "Lemon Squeezy unreachable — try again."),
    ).toBe("upstream_unavailable");
  });

  it("502 (no LS customer record) maps to `upstream_unavailable`", () => {
    expect(
      resolveCheckoutErrorKey(502, "Customer record not found upstream."),
    ).toBe("upstream_unavailable");
  });

  it("other 5xx variants also map to `upstream_unavailable`", () => {
    expect(resolveCheckoutErrorKey(500)).toBe("upstream_unavailable");
    expect(resolveCheckoutErrorKey(504)).toBe("upstream_unavailable");
    expect(resolveCheckoutErrorKey(599)).toBe("upstream_unavailable");
  });

  it("409 (already on plan) maps to `already_on_plan`", () => {
    expect(
      resolveCheckoutErrorKey(409, "Already on the plus plan."),
    ).toBe("already_on_plan");
  });

  it("4xx without dedicated branch falls back to `unknown`", () => {
    expect(resolveCheckoutErrorKey(400)).toBe("unknown");
    expect(resolveCheckoutErrorKey(404)).toBe("unknown");
    expect(resolveCheckoutErrorKey(422)).toBe("unknown");
  });

  it("never returns the raw operator-language detail", () => {
    // Defence in depth: even if a future caller forwards the resolver
    // output into a string concat, the result is one of four
    // allow-listed keys — never the raw 503 detail.
    const detail = "Run scripts/seed_lemonsqueezy.py. and other secrets";
    const allowed = new Set([
      "network",
      "already_on_plan",
      "upstream_unavailable",
      "unknown",
    ]);
    for (const status of [0, 200, 400, 404, 409, 422, 500, 502, 503, 504]) {
      expect(allowed.has(resolveCheckoutErrorKey(status, detail))).toBe(true);
    }
  });
});
