/* Margin calculator panel (MT-44, MT-134, MT-135).
 *
 * Right-hand sticky panel. Inputs:
 *   - plan config pulled from useAdminPricing (editable copy in parent).
 *   - OR rack rates (prop from server component — already fetched).
 *   - Projected daily activity (local state, editable live).
 *
 * MT-134 — units: ``modelPrice.{prompt,completion}`` is USD per 1k
 * tokens. To get cents per single call we multiply by tokens, divide
 * by 1k (per-1k normalisation), and multiply by 100 (USD → cents). The
 * old formula divided by 1k only — yielding USD-per-call but consuming
 * the result as cents-per-call (100× understated, plus a sub-zero margin
 * on heavy users that was being painted as 98% green).
 *
 * MT-135 — staleness: when the OR upstream is unreachable (or any
 * surfaced model maps to ``null``) we render a red "estimate paused"
 * banner and zero out the cost figures so the operator does not see
 * "100% margin" from absent rates. ``lastFetchedAt`` drives the
 * "X minutes ago" hint.
 */
"use client";

import { useTranslations } from "next-intl";
import { useState } from "react";

import { InfoChip } from "@/components/admin/InfoChip";
import type { ModelPriceMap } from "@/lib/openrouter";
import { cn } from "@/lib/utils";

const TOKENS_IN = 500;
const TOKENS_OUT = 200;

// Default assumed daily activity per plan tier.
const DEFAULTS: Record<string, { jobs: number; covers: number; updates: number }> = {
  free:  { jobs: 10,  covers: 0, updates: 1 },
  plus:  { jobs: 30,  covers: 1, updates: 2 },
  pro:   { jobs: 100, covers: 3, updates: 5 },
};

function fmtUsd(cents: number): string {
  const dollars = cents / 100;
  return dollars < 0
    ? `-$${Math.abs(dollars).toFixed(2)}`
    : `$${dollars.toFixed(2)}`;
}

function fmtPct(pct: number): string {
  return `${pct.toFixed(1)}%`;
}

type Props = {
  slug: string;
  priceCents: number;
  monthlyCreditCents: number;
  modelId: string;
  prices: ModelPriceMap;
  // MT-135: server stamp + outage flag.
  lastFetchedAt: string | null;
  upstreamFailed: boolean;
};

type Activity = { jobs: number; covers: number; updates: number };

/** Compute margin figures from plan params + activity assumptions.
 *
 * @param priceCents       - Plan subscription price in cents/month.
 * @param monthlyCreditCents - Included LLM credit in cents/month.
 * @param rackCentsPerCall - Cost per LLM call at OR rack rates in cents.
 * @param totalCallsPerMonth - Total expected LLM calls per user per month.
 * @returns Margin in cents and as a percentage of plan price.
 */
function calcMargin(
  priceCents: number,
  _monthlyCreditCents: number,
  rackCentsPerCall: number,
  totalCallsPerMonth: number,
): { spendCents: number; marginCents: number; marginPct: number } {
  // MT-76: the operator's actual loss is the FULL LLM spend across all
  // calls, not the spend split into "inside credit" + "overage". The
  // included monthly credit is conceptually pre-paid by the
  // subscription price — we already received the cents, so the credit
  // nets out. The pre-fix formula subtracted both ``llmSpendCents``
  // AND ``overageCost``, double-counting every call beyond the
  // included credit and turning healthy plans red on the operator's
  // pricing dashboard. The argument stays in the signature because
  // the calling component still passes the value (kept for downstream
  // use as a label-only display tile if reintroduced).
  void _monthlyCreditCents;
  const llmSpendCents = totalCallsPerMonth * rackCentsPerCall;
  const marginCents = priceCents - llmSpendCents;
  const marginPct = priceCents > 0 ? (marginCents / priceCents) * 100 : 0;
  return { spendCents: llmSpendCents, marginCents, marginPct };
}

function fmtRelative(iso: string | null): string {
  if (!iso) return "—";
  const fetchedMs = Date.parse(iso);
  if (!Number.isFinite(fetchedMs)) return "—";
  const seconds = Math.max(0, Math.floor((Date.now() - fetchedMs) / 1000));
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  return `${Math.floor(minutes / 60)}h ago`;
}

export function MarginCalculator({
  slug,
  priceCents,
  monthlyCreditCents,
  modelId,
  prices,
  lastFetchedAt,
  upstreamFailed,
}: Props): React.ReactElement {
  const t = useTranslations("admin.pricing");

  const defaults = DEFAULTS[slug] ?? DEFAULTS.free;
  const [activity, setActivity] = useState<Activity>(defaults);

  // MT-135: ``null`` is the "rates unknown" sentinel — distinct from a
  // genuine $0.0000. When unknown, pause estimates entirely.
  const rawPrice = modelId ? prices[modelId] : null;
  const ratesUnknown = upstreamFailed || rawPrice === null;
  const modelPrice = rawPrice ?? { prompt: 0, completion: 0 };

  // MT-134: USD/1k * tokens / 1k = USD per call. Multiply by 100 to land
  // in cents per call. The old formula stopped at the per-1k step,
  // leaving a USD value in a variable consumed as cents (100× off).
  const rackCentsPerCall = ratesUnknown
    ? 0
    : ((TOKENS_IN * modelPrice.prompt) + (TOKENS_OUT * modelPrice.completion))
      / 10;

  const totalCallsPerMonth =
    (activity.jobs + activity.covers + activity.updates) * 30;

  const { spendCents, marginCents, marginPct } = calcMargin(
    priceCents,
    monthlyCreditCents,
    rackCentsPerCall,
    totalCallsPerMonth,
  );

  const marginColor = ratesUnknown
    ? "text-muted-foreground"
    : marginPct < 0
      ? "text-red-600 dark:text-red-400"
      : marginPct < 30
        ? "text-amber-600 dark:text-amber-400"
        : "text-emerald-600 dark:text-emerald-400";

  const warningKey = ratesUnknown
    ? "warning_paused"
    : marginPct < 0
      ? "warning_negative"
      : marginPct < 30
        ? "warning_low"
        : "warning_ok";

  function patch(field: keyof Activity, raw: string) {
    const val = Math.max(0, parseInt(raw, 10) || 0);
    setActivity((prev) => ({ ...prev, [field]: val }));
  }

  return (
    <div className="space-y-6 rounded-lg border border-border bg-muted/30 p-5">
      <header>
        <h3 className="text-sm font-semibold uppercase tracking-wider text-muted-foreground">
          {t("section_calculator")}
        </h3>
      </header>

      {/* Activity inputs */}
      <div className="space-y-3">
        <ActivityInput
          label={t("label_jobs_scored_per_day")}
          value={activity.jobs}
          onChange={(v) => patch("jobs", v)}
        />
        <ActivityInput
          label={t("label_cover_letters_per_day")}
          value={activity.covers}
          onChange={(v) => patch("covers", v)}
        />
        <ActivityInput
          label={t("label_updates_per_day")}
          value={activity.updates}
          onChange={(v) => patch("updates", v)}
        />
      </div>

      {/* OR rack rate row — MT-135 surfaces freshness + outage state. */}
      <div
        className={cn(
          "rounded border p-3 text-xs",
          ratesUnknown
            ? "border-red-300 bg-red-50 dark:border-red-800 dark:bg-red-950"
            : "border-border bg-background",
        )}
      >
        <p className="mb-1 font-medium text-muted-foreground">
          {t("label_or_prices")} — {modelId || "—"}
        </p>
        <div className="flex gap-4 font-mono tabular-nums">
          <span>prompt: ${modelPrice.prompt.toFixed(4)}/1k</span>
          <span>completion: ${modelPrice.completion.toFixed(4)}/1k</span>
        </div>
        <p
          className={cn(
            "mt-1",
            ratesUnknown
              ? "font-medium text-red-700 dark:text-red-300"
              : "text-muted-foreground",
          )}
        >
          {ratesUnknown
            ? t("rates_unavailable")
            : `${t("rates_fresh")} ${fmtRelative(lastFetchedAt)}`}
        </p>
      </div>

      {/* Computed outputs — when rates are unknown the figures dim out. */}
      <dl className="space-y-2 text-sm">
        <OutputRow
          label={t("label_monthly_spend")}
          value={ratesUnknown ? "—" : fmtUsd(spendCents)}
        />
        <div className="border-t border-border pt-2">
          <dt className="text-muted-foreground">
            {t("label_margin_usd")}
            <InfoChip id="pricing.markup_floor" />
          </dt>
          <dd className={cn("text-3xl font-mono font-bold tabular-nums", marginColor)}>
            {ratesUnknown ? "—" : fmtUsd(marginCents)}
          </dd>
        </div>
        <OutputRow
          label={t("label_margin_pct")}
          value={ratesUnknown ? "—" : fmtPct(marginPct)}
          valueClass={marginColor}
        />
      </dl>

      {/* Warning strip */}
      <p
        className={cn(
          "rounded-md px-3 py-2 text-xs font-medium",
          ratesUnknown
            ? "bg-red-50 text-red-700 dark:bg-red-950 dark:text-red-300"
            : marginPct < 0
              ? "bg-red-50 text-red-700 dark:bg-red-950 dark:text-red-300"
              : marginPct < 30
                ? "bg-amber-50 text-amber-700 dark:bg-amber-950 dark:text-amber-300"
                : "bg-emerald-50 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300",
        )}
      >
        {t(warningKey)}
      </p>
    </div>
  );
}

function ActivityInput({
  label,
  value,
  onChange,
}: {
  label: string;
  value: number;
  onChange: (v: string) => void;
}): React.ReactElement {
  return (
    <label className="flex items-center justify-between gap-2 text-sm">
      <span className="text-muted-foreground">{label}</span>
      <input
        type="number"
        min={0}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="w-20 rounded border border-border bg-background px-2 py-0.5 text-right font-mono text-xs tabular-nums"
      />
    </label>
  );
}

function OutputRow({
  label,
  value,
  valueClass,
}: {
  label: string;
  value: string;
  valueClass?: string;
}): React.ReactElement {
  return (
    <div className="flex items-baseline justify-between">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className={cn("font-mono tabular-nums", valueClass)}>{value}</dd>
    </div>
  );
}
