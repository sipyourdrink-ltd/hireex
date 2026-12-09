"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  Ban,
  CircleAlert,
  ClipboardCopy,
  CreditCard,
  ExternalLink,
  RefreshCw,
  Users,
  Wallet,
} from "lucide-react";

import laneCopy from "@/messages/lanes/billing.json";

import { AppShell } from "@/components/app-shell";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDate, localePath, type Locale, type MessageValues } from "@/i18n";
import { useAccount } from "@/lib/account";
import { API_BASE } from "@/lib/api-base";
import { money, parsePricing, type PricingDocument } from "@/components/pricing";

type LaneKey = keyof (typeof laneCopy)["en"];

function tc(locale: Locale, key: LaneKey, values: MessageValues = {}): string {
  const catalog = laneCopy[locale] as Partial<Record<LaneKey, string>>;
  const template = catalog[key] ?? laneCopy.en[key];
  return template.replace(/\{(\w+)\}/g, (_match, name: string) =>
    String(values[name] ?? ""),
  );
}

type LedgerLine = {
  id: string;
  bucket: "credit" | "wallet" | string;
  kind: string;
  amount_cents: number;
  reference: string | null;
  description: string;
  created_at: string;
};

type Entitlements = { plan_key: string; features: string[]; limits: Record<string, number> };

export type AccountDocument = {
  plan_key: string | null;
  plan_status: string;
  period_start: string | null;
  period_end: string | null;
  credit_cents: number;
  wallet_cents: number;
  entitlements: Entitlements;
  receipts: LedgerLine[];
  referrals_enabled: boolean;
  referral_payout_cents: number;
};

export type ReferralDocument = {
  enabled: boolean;
  payout_cents: number;
  code: string;
  redemptions: number;
  redeemed: boolean;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

const KINDS = ["grant", "topup", "usage", "refund", "referral", "adjustment"] as const;
const STATUSES = ["none", "active", "past_due", "canceled"] as const;

export function parseAccount(value: unknown): AccountDocument | null {
  if (
    !isRecord(value) ||
    typeof value.credit_cents !== "number" ||
    typeof value.wallet_cents !== "number" ||
    !Array.isArray(value.receipts) ||
    !isRecord(value.entitlements)
  ) {
    return null;
  }
  const receipts: LedgerLine[] = [];
  for (const entry of value.receipts) {
    if (
      !isRecord(entry) ||
      typeof entry.id !== "string" ||
      typeof entry.amount_cents !== "number" ||
      typeof entry.created_at !== "string"
    ) {
      return null;
    }
    receipts.push({
      id: entry.id,
      bucket: typeof entry.bucket === "string" ? entry.bucket : "credit",
      kind: typeof entry.kind === "string" ? entry.kind : "adjustment",
      amount_cents: entry.amount_cents,
      reference: typeof entry.reference === "string" ? entry.reference : null,
      description: typeof entry.description === "string" ? entry.description : "",
      created_at: entry.created_at,
    });
  }
  const features = Array.isArray(value.entitlements.features)
    ? value.entitlements.features.filter((item): item is string => typeof item === "string")
    : [];
  return {
    plan_key: typeof value.plan_key === "string" ? value.plan_key : null,
    plan_status: typeof value.plan_status === "string" ? value.plan_status : "none",
    period_start: typeof value.period_start === "string" ? value.period_start : null,
    period_end: typeof value.period_end === "string" ? value.period_end : null,
    credit_cents: value.credit_cents,
    wallet_cents: value.wallet_cents,
    entitlements: { plan_key: String(value.entitlements.plan_key ?? "free"), features, limits: {} },
    receipts,
    referrals_enabled: value.referrals_enabled === true,
    referral_payout_cents:
      typeof value.referral_payout_cents === "number" ? value.referral_payout_cents : 0,
  };
}

export function parseReferrals(value: unknown): ReferralDocument | null {
  if (!isRecord(value) || typeof value.code !== "string" || typeof value.enabled !== "boolean") {
    return null;
  }
  return {
    enabled: value.enabled,
    payout_cents: typeof value.payout_cents === "number" ? value.payout_cents : 0,
    code: value.code,
    redemptions: typeof value.redemptions === "number" ? value.redemptions : 0,
    redeemed: value.redeemed === true,
  };
}

async function getJson(path: string): Promise<unknown> {
  const response = await fetch(`${API_BASE}${path}`, { cache: "no-store" });
  if (!response.ok) {
    throw new Error(`${path} responded ${response.status}`);
  }
  return response.json();
}

function statusLabel(locale: Locale, status: string): string {
  const known = (STATUSES as readonly string[]).includes(status) ? status : "none";
  return tc(locale, `billing.status.${known}` as LaneKey);
}

function kindLabel(locale: Locale, kind: string): string {
  const known = (KINDS as readonly string[]).includes(kind) ? kind : "adjustment";
  return tc(locale, `billing.kind.${known}` as LaneKey);
}

function bucketLabel(locale: Locale, bucket: string): string {
  return tc(
    locale,
    bucket === "wallet" ? "billing.bucket.wallet" : "billing.bucket.credit",
  );
}

function StatusBadge({ locale, status }: { locale: Locale; status: string }) {
  const variant =
    status === "active" ? "default" : status === "past_due" ? "destructive" : "secondary";
  return <Badge variant={variant}>{statusLabel(locale, status)}</Badge>;
}

export function BillingAccountPage({
  locale,
  redirect,
}: {
  locale: Locale;
  redirect?: (url: string) => void;
}) {
  const account = useAccount();
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [document, setDocument] = useState<AccountDocument | null>(null);
  const [pricing, setPricing] = useState<PricingDocument | null>(null);
  const [referrals, setReferrals] = useState<ReferralDocument | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [redeemCode, setRedeemCode] = useState("");
  const [copied, setCopied] = useState(false);

  const load = useCallback(async () => {
    setState("loading");
    try {
      const [accountBody, pricingBody, referralBody] = await Promise.all([
        getJson("/billing/account"),
        getJson("/pricing"),
        getJson("/billing/referrals"),
      ]);
      const parsed = parseAccount(accountBody);
      const parsedPricing = parsePricing(pricingBody);
      const parsedReferrals = parseReferrals(referralBody);
      if (parsed === null || parsedPricing === null || parsedReferrals === null) {
        throw new Error("billing response is malformed");
      }
      setDocument(parsed);
      setPricing(parsedPricing);
      setReferrals(parsedReferrals);
      setState("ready");
    } catch {
      setState("error");
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    const run = async () => {
      try {
        const [accountBody, pricingBody, referralBody] = await Promise.all([
          getJson("/billing/account"),
          getJson("/pricing"),
          getJson("/billing/referrals"),
        ]);
        if (cancelled) {
          return;
        }
        const parsed = parseAccount(accountBody);
        const parsedPricing = parsePricing(pricingBody);
        const parsedReferrals = parseReferrals(referralBody);
        if (parsed === null || parsedPricing === null || parsedReferrals === null) {
          throw new Error("billing response is malformed");
        }
        setDocument(parsed);
        setPricing(parsedPricing);
        setReferrals(parsedReferrals);
        setState("ready");
      } catch {
        if (!cancelled) {
          setState("error");
        }
      }
    };
    void run();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, []);

  const goto = (url: string) => {
    (redirect ?? ((target: string) => window.location.assign(target)))(url);
  };

  const start = async (path: string, body: Record<string, unknown> | null, key: string) => {
    setBusy(key);
    setFailure(null);
    setNotice(null);
    try {
      const response = await fetch(`${API_BASE}${path}`, {
        method: "POST",
        headers: body ? { "content-type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined,
        cache: "no-store",
      });
      const payload: unknown = await response.json().catch(() => null);
      const url = isRecord(payload) && typeof payload.url === "string" ? payload.url : null;
      if (!response.ok || url === null) {
        throw new Error(`${path} responded ${response.status}`);
      }
      goto(url);
    } catch {
      setFailure(tc(locale, "billing.actionFailed"));
    } finally {
      setBusy(null);
    }
  };

  const copyCode = async () => {
    if (referrals === null || typeof navigator === "undefined" || !navigator.clipboard) {
      return;
    }
    try {
      await navigator.clipboard.writeText(referrals.code);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };

  const redeem = async () => {
    const code = redeemCode.trim();
    if (!code) {
      return;
    }
    setBusy("redeem");
    setFailure(null);
    setNotice(null);
    try {
      const response = await fetch(`${API_BASE}/billing/referrals/redeem`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ code }),
        cache: "no-store",
      });
      if (!response.ok) {
        throw new Error(`redeem responded ${response.status}`);
      }
      setNotice(tc(locale, "billing.redeemed"));
      setRedeemCode("");
      await load();
    } catch {
      setFailure(tc(locale, "billing.redeemFailed"));
    } finally {
      setBusy(null);
    }
  };

  const enabled = pricing?.enabled === true;
  const planName = (() => {
    if (document?.plan_key == null) {
      return tc(locale, "billing.status.none");
    }
    const match = pricing?.plans.find((plan) => plan.key === document.plan_key);
    return match?.name ?? document.plan_key;
  })();
  const currency = pricing?.currency ?? "USD";

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, "/billing")}
    >
      <div className="mx-auto grid w-full max-w-4xl gap-6" data-testid="billing-page">
        <header className="grid gap-2">
          <h1 className="text-2xl font-semibold tracking-tight">
            <Wallet className="me-2 inline size-5" aria-hidden />
            {tc(locale, "billing.title")}
          </h1>
          <p className="max-w-prose text-sm text-muted-foreground">
            {tc(locale, "billing.lede")}
          </p>
          <Link
            href={localePath(locale, "/pricing")}
            className="w-fit text-sm underline underline-offset-2"
          >
            {tc(locale, "billing.linkPricing")}
          </Link>
        </header>

        {state === "loading" ? (
          <div className="grid gap-4" aria-busy="true">
            <Skeleton className="h-32 w-full" />
            <Skeleton className="h-48 w-full" />
            <span className="sr-only">{tc(locale, "billing.loading")}</span>
          </div>
        ) : null}

        {state === "error" ? (
          <Card role="alert">
            <CardContent className="flex flex-wrap items-center gap-3 pt-6 text-sm">
              <CircleAlert className="size-4 text-destructive" aria-hidden />
              <span>{tc(locale, "billing.error")}</span>
              <Button variant="outline" type="button" onClick={() => void load()}>
                <RefreshCw className="me-1 size-4" aria-hidden />
                {tc(locale, "billing.retry")}
              </Button>
            </CardContent>
          </Card>
        ) : null}

        {state === "ready" && document !== null ? (
          <>
            {!enabled ? (
              <Card data-testid="billing-disabled" className="border-dashed">
                <CardHeader>
                  <CardTitle>
                    <h2 className="flex items-center gap-2 text-base font-semibold">
                      <Ban className="size-4" aria-hidden />
                      {tc(locale, "billing.disabledTitle")}
                    </h2>
                  </CardTitle>
                  <CardDescription>{tc(locale, "billing.disabledBody")}</CardDescription>
                </CardHeader>
              </Card>
            ) : null}

            {failure ? (
              <p role="alert" className="text-sm text-destructive">
                {failure}
              </p>
            ) : null}
            {notice ? <p className="text-sm text-muted-foreground">{notice}</p> : null}

            <div className="grid gap-4 sm:grid-cols-2">
              <Card>
                <CardHeader>
                  <CardDescription>{tc(locale, "billing.planLabel")}</CardDescription>
                  <CardTitle>
                    <h2 className="flex items-center gap-2 text-base font-semibold">
                      <CreditCard className="size-4" aria-hidden />
                      {planName}
                      <StatusBadge locale={locale} status={document.plan_status} />
                    </h2>
                  </CardTitle>
                  {document.period_end ? (
                    <CardDescription>
                      {tc(locale, "billing.periodEnds", {
                        date: formatDate(locale, new Date(document.period_end)),
                      })}
                    </CardDescription>
                  ) : null}
                </CardHeader>
                <CardContent className="flex flex-wrap gap-2">
                  <Button
                    type="button"
                    variant="outline"
                    className="min-h-11 sm:min-h-8"
                    disabled={!enabled || busy === "portal"}
                    onClick={() => void start("/billing/portal", null, "portal")}
                  >
                    <ExternalLink className="me-1 size-4" aria-hidden />
                    {tc(locale, "billing.portal")}
                  </Button>
                </CardContent>
              </Card>

              <Card>
                <CardContent className="grid gap-2 pt-6">
                  <div className="flex items-baseline justify-between gap-2">
                    <span className="text-sm text-muted-foreground">
                      {tc(locale, "billing.creditBalance")}
                    </span>
                    <span className="text-lg font-semibold tabular-nums">
                      {money(locale, document.credit_cents, currency)}
                    </span>
                  </div>
                  <div className="flex items-baseline justify-between gap-2">
                    <span className="text-sm text-muted-foreground">
                      {tc(locale, "billing.walletBalance")}
                    </span>
                    <span className="text-lg font-semibold tabular-nums">
                      {money(locale, document.wallet_cents, currency)}
                    </span>
                  </div>
                </CardContent>
              </Card>
            </div>

            <Card>
              <CardHeader>
                <CardTitle>
                  <h2 className="text-base font-semibold">{tc(locale, "billing.entitlements")}</h2>
                </CardTitle>
              </CardHeader>
              <CardContent>
                {document.entitlements.features.length === 0 ? (
                  <p className="text-sm text-muted-foreground">
                    {tc(locale, "billing.noEntitlements")}
                  </p>
                ) : (
                  <ul className="flex flex-wrap gap-2">
                    {document.entitlements.features.map((feature) => (
                      <li key={feature}>
                        <Badge variant="secondary">{feature}</Badge>
                      </li>
                    ))}
                  </ul>
                )}
              </CardContent>
            </Card>

            {enabled && pricing !== null && pricing.topup_amounts_cents.length > 0 ? (
              <Card>
                <CardHeader>
                  <CardTitle>
                    <h2 className="text-base font-semibold">{tc(locale, "billing.topupTitle")}</h2>
                  </CardTitle>
                  <CardDescription>{tc(locale, "billing.topupBody")}</CardDescription>
                </CardHeader>
                <CardContent className="flex flex-wrap gap-2">
                  {pricing.topup_amounts_cents.map((amount) => (
                    <Button
                      key={amount}
                      type="button"
                      variant="outline"
                      className="min-h-11 sm:min-h-8"
                      disabled={busy !== null}
                      onClick={() =>
                        void start("/billing/topup", { amount_cents: amount }, `topup-${amount}`)
                      }
                    >
                      {tc(locale, "billing.topupButton", {
                        amount: money(locale, amount, currency),
                      })}
                    </Button>
                  ))}
                </CardContent>
              </Card>
            ) : null}

            <Card>
              <CardHeader>
                <CardTitle>
                  <h2 className="text-base font-semibold">{tc(locale, "billing.receipts")}</h2>
                </CardTitle>
              </CardHeader>
              <CardContent>
                {document.receipts.length === 0 ? (
                  <p className="text-sm text-muted-foreground">
                    {tc(locale, "billing.receiptsEmpty")}
                  </p>
                ) : (
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead scope="col">{tc(locale, "billing.receipts")}</TableHead>
                        <TableHead scope="col">{tc(locale, "billing.creditBalance")}</TableHead>
                        <TableHead scope="col" className="text-end">
                          {tc(locale, "billing.walletBalance")}
                        </TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {document.receipts.map((line) => (
                        <TableRow key={line.id}>
                          <TableCell>
                            <div className="font-medium">{kindLabel(locale, line.kind)}</div>
                            <div className="text-xs text-muted-foreground">
                              {bucketLabel(locale, line.bucket)} ·{" "}
                              {formatDate(locale, new Date(line.created_at))}
                            </div>
                          </TableCell>
                          <TableCell className="text-xs text-muted-foreground">
                            {line.description}
                          </TableCell>
                          <TableCell
                            className={`text-end tabular-nums ${
                              line.amount_cents < 0 ? "text-destructive" : ""
                            }`}
                          >
                            {money(locale, line.amount_cents, currency)}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                )}
              </CardContent>
            </Card>

            {referrals !== null ? (
              <Card>
                <CardHeader>
                  <CardTitle>
                    <h2 className="flex items-center gap-2 text-base font-semibold">
                      <Users className="size-4" aria-hidden />
                      {tc(locale, "billing.referralsTitle")}
                    </h2>
                  </CardTitle>
                  <CardDescription>
                    {tc(locale, "billing.redemptions", { count: referrals.redemptions })}
                  </CardDescription>
                </CardHeader>
                <CardContent className="grid gap-4">
                  <div className="grid gap-1.5">
                    <Label htmlFor="referral-code">{tc(locale, "billing.referralCode")}</Label>
                    <div className="flex flex-wrap items-center gap-2">
                      <Input
                        id="referral-code"
                        readOnly
                        value={referrals.code}
                        className="w-fit font-mono"
                      />
                      <Button type="button" variant="outline" onClick={() => void copyCode()}>
                        <ClipboardCopy className="me-1 size-4" aria-hidden />
                        {tc(locale, copied ? "billing.copied" : "billing.copy")}
                      </Button>
                    </div>
                  </div>

                  {referrals.enabled && referrals.payout_cents > 0 ? (
                    <p className="text-sm text-muted-foreground">
                      {tc(locale, "billing.referralPayout", {
                        amount: money(locale, referrals.payout_cents, currency),
                      })}
                    </p>
                  ) : (
                    <p className="text-sm text-muted-foreground">
                      {tc(locale, "billing.referralDisabled")}
                    </p>
                  )}

                  <div className="grid gap-1.5">
                    <Label htmlFor="redeem-code">{tc(locale, "billing.redeemTitle")}</Label>
                    <p className="text-sm text-muted-foreground">{tc(locale, "billing.redeemBody")}</p>
                    <div className="flex flex-wrap gap-2">
                      <Input
                        id="redeem-code"
                        value={redeemCode}
                        onChange={(event) => setRedeemCode(event.target.value)}
                        placeholder={tc(locale, "billing.redeemPlaceholder")}
                        className="w-40"
                      />
                      <Button
                        type="button"
                        className="min-h-11 sm:min-h-8"
                        disabled={!referrals.enabled || busy !== null || redeemCode.trim() === ""}
                        onClick={() => void redeem()}
                      >
                        {tc(locale, "billing.redeem")}
                      </Button>
                    </div>
                  </div>
                </CardContent>
              </Card>
            ) : null}
          </>
        ) : null}
      </div>
    </AppShell>
  );
}
