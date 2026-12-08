"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Ban, CircleAlert, CreditCard, ReceiptText, RefreshCw, Sparkles } from "lucide-react";

import laneCopy from "@/messages/lanes/billing.json";

import { AppShell } from "@/components/app-shell";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { localePath, type Locale, type MessageValues } from "@/i18n";
import { useAccount } from "@/lib/account";
import { API_BASE } from "@/lib/api-base";

type LaneKey = keyof (typeof laneCopy)["en"];

function tc(locale: Locale, key: LaneKey, values: MessageValues = {}): string {
  const catalog = laneCopy[locale] as Partial<Record<LaneKey, string>>;
  const template = catalog[key] ?? laneCopy.en[key];
  return template.replace(/\{(\w+)\}/g, (_match, name: string) =>
    String(values[name] ?? ""),
  );
}

export function money(locale: Locale, cents: number, currency: string): string {
  try {
    return new Intl.NumberFormat(locale, {
      style: "currency",
      currency,
      maximumFractionDigits: 2,
    }).format(cents / 100);
  } catch {
    return `${(cents / 100).toFixed(2)} ${currency}`;
  }
}

export type PricingPlan = {
  key: string;
  name: string;
  description: string;
  price_cents: number;
  credit_cents: number;
  currency: string;
  interval: "month" | "quarter" | string;
  features: string[];
  limits: Record<string, number>;
  active: boolean;
  sort_order: number;
};

export type PricingDocument = {
  enabled: boolean;
  provider: string;
  reason: string | null;
  currency: string;
  plans: PricingPlan[];
  quarterly_enabled: boolean;
  referrals_enabled: boolean;
  topup_amounts_cents: number[];
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function parsePricing(value: unknown): PricingDocument | null {
  if (!isRecord(value) || typeof value.enabled !== "boolean" || !Array.isArray(value.plans)) {
    return null;
  }
  const plans: PricingPlan[] = [];
  for (const entry of value.plans) {
    if (
      !isRecord(entry) ||
      typeof entry.key !== "string" ||
      typeof entry.name !== "string" ||
      typeof entry.price_cents !== "number" ||
      typeof entry.credit_cents !== "number"
    ) {
      return null;
    }
    plans.push({
      key: entry.key,
      name: entry.name,
      description: typeof entry.description === "string" ? entry.description : "",
      price_cents: entry.price_cents,
      credit_cents: entry.credit_cents,
      currency: typeof entry.currency === "string" ? entry.currency : "USD",
      interval: typeof entry.interval === "string" ? entry.interval : "month",
      features: Array.isArray(entry.features)
        ? entry.features.filter((item): item is string => typeof item === "string")
        : [],
      limits: isRecord(entry.limits)
        ? Object.fromEntries(
            Object.entries(entry.limits).filter(
              (pair): pair is [string, number] => typeof pair[1] === "number",
            ),
          )
        : {},
      active: entry.active !== false,
      sort_order: typeof entry.sort_order === "number" ? entry.sort_order : 0,
    });
  }
  const topups = Array.isArray(value.topup_amounts_cents)
    ? value.topup_amounts_cents.filter((amount): amount is number => typeof amount === "number")
    : [];
  return {
    enabled: value.enabled,
    provider: typeof value.provider === "string" ? value.provider : "none",
    reason: typeof value.reason === "string" ? value.reason : null,
    currency: typeof value.currency === "string" ? value.currency : "USD",
    plans,
    quarterly_enabled: value.quarterly_enabled === true,
    referrals_enabled: value.referrals_enabled === true,
    topup_amounts_cents: topups,
  };
}

async function fetchPricing(signal?: AbortSignal): Promise<PricingDocument> {
  const response = await fetch(`${API_BASE}/pricing`, { cache: "no-store", signal });
  if (!response.ok) {
    throw new Error(`pricing responded ${response.status}`);
  }
  const document = parsePricing(await response.json());
  if (document === null) {
    throw new Error("pricing response is malformed");
  }
  return document;
}

export function PlanCard({
  locale,
  plan,
  purchasable,
  onChoose,
  choosing,
}: {
  locale: Locale;
  plan: PricingPlan;
  purchasable: boolean;
  onChoose: (plan: PricingPlan) => void;
  choosing: boolean;
}) {
  return (
    <Card data-testid={`plan-${plan.key}`} className="flex flex-col">
      <CardHeader>
        <CardTitle>
          <h2 className="text-base font-semibold">{plan.name}</h2>
        </CardTitle>
        <CardDescription>{plan.description}</CardDescription>
      </CardHeader>
      <CardContent className="grid gap-3 text-sm">
        <p className="text-2xl font-semibold tabular-nums">
          {money(locale, plan.price_cents, plan.currency)}
          <span className="ms-2 text-xs font-normal text-muted-foreground">
            {plan.interval === "quarter"
              ? tc(locale, "pricing.perQuarter")
              : tc(locale, "pricing.perMonth")}
          </span>
        </p>
        <p className="text-muted-foreground">
          {tc(locale, "pricing.credit", {
            amount: money(locale, plan.credit_cents, plan.currency),
          })}
        </p>
        {plan.features.length > 0 ? (
          <ul className="grid gap-1.5 text-muted-foreground">
            {plan.features.map((feature) => (
              <li key={feature} className="flex items-start gap-2">
                <Sparkles className="mt-0.5 size-3.5 shrink-0" aria-hidden />
                <span>{feature}</span>
              </li>
            ))}
          </ul>
        ) : null}
      </CardContent>
      <CardFooter className="mt-auto">
        <Button
          type="button"
          className="min-h-11 w-full sm:min-h-9"
          disabled={!purchasable || choosing}
          onClick={() => onChoose(plan)}
        >
          {choosing
            ? tc(locale, "pricing.choosing")
            : purchasable
              ? tc(locale, "pricing.choose", { plan: plan.name })
              : tc(locale, "pricing.unavailable")}
        </Button>
      </CardFooter>
    </Card>
  );
}

export function PricingPage({
  locale,
  redirect,
}: {
  locale: Locale;
  redirect?: (url: string) => void;
}) {
  const account = useAccount();
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [document, setDocument] = useState<PricingDocument | null>(null);
  const [choosing, setChoosing] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);

  const load = useCallback(async (signal?: AbortSignal) => {
    setState("loading");
    try {
      const next = await fetchPricing(signal);
      setDocument(next);
      setState("ready");
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") {
        return;
      }
      setState("error");
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const run = async () => {
      try {
        const next = await fetchPricing(controller.signal);
        if (controller.signal.aborted) {
          return;
        }
        setDocument(next);
        setState("ready");
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError") {
          return;
        }
        if (!controller.signal.aborted) {
          setState("error");
        }
      }
    };
    void run();
    return () => controller.abort();
  }, []);

  const choose = async (plan: PricingPlan) => {
    setChoosing(plan.key);
    setFailure(null);
    try {
      const response = await fetch(`${API_BASE}/billing/checkout`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ plan_key: plan.key }),
        cache: "no-store",
      });
      const body: unknown = await response.json().catch(() => null);
      const url = isRecord(body) && typeof body.url === "string" ? body.url : null;
      if (!response.ok || url === null) {
        throw new Error(`checkout responded ${response.status}`);
      }
      (redirect ?? ((target: string) => window.location.assign(target)))(url);
    } catch {
      setFailure(tc(locale, "pricing.checkoutFailed"));
    } finally {
      setChoosing(null);
    }
  };

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, "/pricing")}
    >
      <div className="mx-auto grid w-full max-w-5xl gap-6" data-testid="pricing-page">
        <header className="grid gap-2">
          <h1 className="text-2xl font-semibold tracking-tight">
            <CreditCard className="me-2 inline size-5" aria-hidden />
            {tc(locale, "pricing.title")}
          </h1>
          <p className="max-w-prose text-sm text-muted-foreground">
            {tc(locale, "pricing.lede")}
          </p>
        </header>

        {state === "loading" ? (
          <div className="grid gap-4 sm:grid-cols-2" aria-busy="true">
            <Skeleton className="h-56 w-full" />
            <Skeleton className="h-56 w-full" />
            <span className="sr-only">{tc(locale, "pricing.loading")}</span>
          </div>
        ) : null}

        {state === "error" ? (
          <Card role="alert">
            <CardContent className="flex flex-wrap items-center gap-3 pt-6 text-sm">
              <CircleAlert className="size-4 text-destructive" aria-hidden />
              <span>{tc(locale, "pricing.error")}</span>
              <Button variant="outline" type="button" onClick={() => void load()}>
                <RefreshCw className="me-1 size-4" aria-hidden />
                {tc(locale, "pricing.retry")}
              </Button>
            </CardContent>
          </Card>
        ) : null}

        {state === "ready" && document !== null ? (
          <>
            {!document.enabled ? (
              <Card data-testid="pricing-disabled" className="border-dashed">
                <CardHeader>
                  <CardTitle>
                    <h2 className="flex items-center gap-2 text-base font-semibold">
                      <Ban className="size-4" aria-hidden />
                      {tc(locale, "pricing.disabledTitle")}
                    </h2>
                  </CardTitle>
                  <CardDescription>{tc(locale, "pricing.disabledBody")}</CardDescription>
                </CardHeader>
              </Card>
            ) : null}

            {document.plans.length === 0 ? (
              <p className="text-sm text-muted-foreground">{tc(locale, "pricing.noPlans")}</p>
            ) : (
              <div className="grid gap-4 sm:grid-cols-2">
                {document.plans.map((plan) => (
                  <PlanCard
                    key={plan.key}
                    locale={locale}
                    plan={plan}
                    purchasable={document.enabled}
                    onChoose={(item) => void choose(item)}
                    choosing={choosing === plan.key}
                  />
                ))}
              </div>
            )}

            {failure ? (
              <p role="alert" className="text-sm text-destructive">
                {failure}
              </p>
            ) : null}

            <div className="flex flex-wrap gap-2 text-sm">
              {document.quarterly_enabled ? (
                <Badge variant="secondary">{tc(locale, "pricing.quarterlyNote")}</Badge>
              ) : null}
              {document.referrals_enabled ? (
                <Badge variant="secondary">{tc(locale, "pricing.referralNote")}</Badge>
              ) : null}
            </div>

            <Card>
              <CardHeader>
                <CardTitle>
                  <h2 className="text-base font-semibold">{tc(locale, "pricing.freeTitle")}</h2>
                </CardTitle>
                <CardDescription>{tc(locale, "pricing.freeBody")}</CardDescription>
              </CardHeader>
              <CardContent className="flex flex-wrap gap-2">
                <Button asChild variant="outline" className="min-h-11 sm:min-h-8">
                  <Link href={localePath(locale, "/billing")}>
                    <ReceiptText className="me-1 size-4" aria-hidden />
                    {tc(locale, "pricing.accountLink")}
                  </Link>
                </Button>
              </CardContent>
            </Card>
          </>
        ) : null}
      </div>
    </AppShell>
  );
}
