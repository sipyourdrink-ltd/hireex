import { createElement } from "react";

import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

const routerMock = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  usePathname: () => "/pricing",
  useRouter: () => routerMock,
  useParams: () => ({}),
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) =>
    createElement("a", { href, ...props }, children),
}));

import { BillingAccountPage } from "@/components/billing-account";
import { PricingPage } from "@/components/pricing";

type RecordedCall = { url: string; method: string; body: Record<string, unknown> | null };

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

const ACCOUNT = {
  id: "11111111-1111-1111-1111-111111111111",
  role: "owner",
  auth_mode: "local",
  created_at: "2026-12-01T09:00:00Z",
};

const PLUS = {
  key: "plus",
  name: "Plus",
  description: "Synthetic plan",
  price_cents: 900,
  credit_cents: 500,
  currency: "USD",
  interval: "month",
  features: ["scores", "discovery"],
  limits: { discovery_runs: 10 },
  active: true,
  sort_order: 1,
};

const PRO = {
  ...PLUS,
  key: "pro",
  name: "Pro",
  price_cents: 2900,
  credit_cents: 2500,
  features: ["scores", "discovery", "automation"],
  limits: { discovery_runs: 100 },
  sort_order: 2,
};

function pricingDocument(overrides: Record<string, unknown> = {}) {
  return {
    enabled: true,
    provider: "fake",
    reason: null,
    currency: "USD",
    plans: [PLUS, PRO],
    quarterly_enabled: false,
    referrals_enabled: false,
    topup_amounts_cents: [500, 1000],
    ...overrides,
  };
}

const BILLING_ACCOUNT = {
  plan_key: "plus",
  plan_status: "active",
  period_start: "2026-12-01T00:00:00Z",
  period_end: "2027-01-01T00:00:00Z",
  credit_cents: 1500,
  wallet_cents: 700,
  entitlements: { plan_key: "plus", features: ["scores", "discovery"], limits: {} },
  receipts: [
    {
      id: "22222222-2222-2222-2222-222222222222",
      bucket: "credit",
      kind: "grant",
      amount_cents: 500,
      reference: "grant:sub_1:2026-12",
      description: "Plus monthly credit",
      created_at: "2026-12-01T00:00:00Z",
    },
    {
      id: "33333333-3333-3333-3333-333333333333",
      bucket: "wallet",
      kind: "usage",
      amount_cents: -300,
      reference: "usage:run:1:wallet",
      description: "model usage",
      created_at: "2026-12-02T00:00:00Z",
    },
  ],
  referrals_enabled: false,
  referral_payout_cents: 0,
};

const REFERRALS = {
  enabled: false,
  payout_cents: 0,
  code: "HXABCDEF12",
  redemptions: 0,
  redeemed: false,
};

type Options = {
  pricing?: Record<string, unknown>;
  account?: Record<string, unknown>;
  referrals?: Record<string, unknown>;
  pricingStatus?: number;
  accountStatus?: number;
  checkout?: { status: number; url?: string };
  mutation?: { status: number; url?: string };
};

function installFetch(options: Options = {}) {
  const calls: RecordedCall[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body
      ? (JSON.parse(String(init.body)) as Record<string, unknown>)
      : null;
    calls.push({ url, method, body });

    if (url.endsWith("/api/account")) {
      if (options.accountStatus && options.accountStatus !== 200) {
        return jsonResponse({ detail: "down" }, options.accountStatus);
      }
      return jsonResponse(ACCOUNT);
    }
    if (url.endsWith("/api/pricing")) {
      if (options.pricingStatus && options.pricingStatus !== 200) {
        return jsonResponse({ detail: "down" }, options.pricingStatus);
      }
      return jsonResponse(options.pricing ?? pricingDocument());
    }
    if (url.endsWith("/api/billing/account")) {
      if (options.accountStatus && options.accountStatus !== 200) {
        return jsonResponse({ detail: "down" }, options.accountStatus);
      }
      return jsonResponse(options.account ?? BILLING_ACCOUNT);
    }
    if (url.endsWith("/api/billing/referrals")) {
      return jsonResponse(options.referrals ?? REFERRALS);
    }
    if (url.endsWith("/api/billing/checkout") && method === "POST") {
      const outcome = options.checkout ?? { status: 200, url: "https://checkout.example.test/plus" };
      if (outcome.status !== 200) {
        return jsonResponse({ detail: "billing provider rejected the request" }, outcome.status);
      }
      return jsonResponse({ url: outcome.url });
    }
    if (
      method === "POST" &&
      (url.endsWith("/api/billing/topup") ||
        url.endsWith("/api/billing/portal") ||
        url.endsWith("/api/billing/referrals/redeem"))
    ) {
      const outcome = options.mutation ?? { status: 200, url: "https://portal.example.test/1" };
      if (outcome.status !== 200) {
        return jsonResponse({ detail: "refused" }, outcome.status);
      }
      return jsonResponse({ url: outcome.url, code: REFERRALS.code, enabled: true });
    }
    return jsonResponse({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, fetchMock };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("pricing page", () => {
  it("states honestly that billing is not configured and offers no checkout", async () => {
    const { calls } = installFetch({
      pricing: pricingDocument({
        enabled: false,
        reason: "provider_not_configured",
        plans: [],
        topup_amounts_cents: [],
      }),
    });
    render(createElement(PricingPage, { locale: "en", redirect: vi.fn() }));

    expect(await screen.findByTestId("pricing-disabled")).toBeTruthy();
    expect(screen.getByText(/Billing is not configured on this server/)).toBeTruthy();
    expect(screen.getByText(/No plans have been published yet/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Choose/i })).toBeNull();
    expect(calls.some((call) => call.url.includes("/api/billing/checkout"))).toBe(false);
  });

  it("shows the configured plan matrix with prices and credit", async () => {
    installFetch();
    render(createElement(PricingPage, { locale: "en", redirect: vi.fn() }));

    const plus = await screen.findByTestId("plan-plus");
    expect(plus.textContent).toContain("$9.00");
    expect(plus.textContent).toContain("Includes $5.00 of monthly credit");
    expect(screen.getByTestId("plan-pro").textContent).toContain("$29.00");
    expect(screen.queryByTestId("pricing-disabled")).toBeNull();
    expect(screen.queryByText(/Quarterly billing is available/)).toBeNull();
    expect(screen.queryByText(/referral programme is enabled/)).toBeNull();
  });

  it("hands off to the provider checkout once and reports a refusal without redirect", async () => {
    const redirect = vi.fn();
    const { calls } = installFetch({
      checkout: { status: 502 },
    });
    render(createElement(PricingPage, { locale: "en", redirect }));

    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Choose Plus" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Checkout could not be started. Nothing was charged.",
    );
    expect(redirect).not.toHaveBeenCalled();
    const checkoutCalls = calls.filter((call) => call.url.endsWith("/api/billing/checkout"));
    expect(checkoutCalls).toHaveLength(1);
    expect(checkoutCalls[0].body).toEqual({ plan_key: "plus" });
  });

  it("redirects to the provider when checkout succeeds", async () => {
    const redirect = vi.fn();
    installFetch({ checkout: { status: 200, url: "https://checkout.example.test/plus" } });
    render(createElement(PricingPage, { locale: "en", redirect }));

    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Choose Pro" }));

    await waitFor(() => expect(redirect).toHaveBeenCalledWith("https://checkout.example.test/plus"));
  });

  it("renders the Hebrew disabled state", async () => {
    installFetch({
      pricing: pricingDocument({ enabled: false, plans: [], topup_amounts_cents: [] }),
    });
    render(createElement(PricingPage, { locale: "he", redirect: vi.fn() }));

    expect(await screen.findByText(/החיוב אינו מוגדר בשרת הזה/)).toBeTruthy();
  });

  it("offers a retry when pricing cannot be read", async () => {
    installFetch({ pricingStatus: 503 });
    render(createElement(PricingPage, { locale: "en", redirect: vi.fn() }));

    expect(await screen.findByText("Pricing could not be read.")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Retry/ })).toBeTruthy();
  });
});

describe("billing account page", () => {
  it("shows plan, credit, wallet, receipts and the disabled referral notice", async () => {
    installFetch();
    render(createElement(BillingAccountPage, { locale: "en", redirect: vi.fn() }));

    expect(await screen.findByText("Plus")).toBeTruthy();
    expect(screen.getByText("$15.00")).toBeTruthy();
    expect(screen.getByText("$7.00")).toBeTruthy();
    expect(screen.getAllByText("Plan credit").length).toBeGreaterThan(0);
    expect(screen.getByDisplayValue("HXABCDEF12")).toBeTruthy();
    expect(screen.getByText(/referral programme is not enabled/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Redeem" })).toBeDisabled();
  });

  it("shows the not-configured notice without claiming success", async () => {
    installFetch({
      pricing: pricingDocument({ enabled: false, plans: [], topup_amounts_cents: [] }),
    });
    render(createElement(BillingAccountPage, { locale: "en", redirect: vi.fn() }));

    expect(await screen.findByTestId("billing-disabled")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Manage subscription/ })).toBeDisabled();
    expect(screen.queryByRole("button", { name: /Add \$/ })).toBeNull();
  });

  it("starts a fixed top-up through the provider", async () => {
    const redirect = vi.fn();
    const { calls } = installFetch({
      mutation: { status: 200, url: "https://checkout.example.test/topup" },
    });
    render(createElement(BillingAccountPage, { locale: "en", redirect }));

    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Add $5.00" }));

    await waitFor(() =>
      expect(redirect).toHaveBeenCalledWith("https://checkout.example.test/topup"),
    );
    const topup = calls.find((call) => call.url.endsWith("/api/billing/topup"));
    expect(topup?.body).toEqual({ amount_cents: 500 });
  });

  it("surfaces a failed account read with a retry", async () => {
    installFetch({ accountStatus: 500 });
    render(createElement(BillingAccountPage, { locale: "en", redirect: vi.fn() }));

    expect(await screen.findByText("The billing account could not be read.")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Retry/ })).toBeTruthy();
  });

  it("shows referral payout only when the programme is enabled with an amount", async () => {
    installFetch({
      referrals: { ...REFERRALS, enabled: true, payout_cents: 300 },
    });
    render(createElement(BillingAccountPage, { locale: "en", redirect: vi.fn() }));

    expect(await screen.findByText(/Referrer credit per sign-up/)).toBeTruthy();
    expect(screen.queryByText(/referral programme is not enabled/)).toBeNull();
  });
});
