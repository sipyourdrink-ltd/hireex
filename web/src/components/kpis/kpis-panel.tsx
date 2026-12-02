/* MT-872 — admin KPI tab body.
 *
 * Six KPI cards (MAU, Paid users, MRR, OR daily spend, Drain rate,
 * Free→Paid conversion) plus two 30-day line charts (OR spend over
 * time + signups over time). Single ``useKpis`` query — the backend
 * returns everything in one shot.
 */
"use client";

import { useTranslations } from "next-intl";

import { KpiCard } from "@/components/kpis/kpi-card";
import {
  KpiLineChart,
  type KpiChartPoint,
} from "@/components/kpis/kpi-chart";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  AdminFetchError,
  useKpis,
  type KpiSnapshot,
} from "@/lib/admin";

function fmtCents(cents: number): string {
  return `$${(cents / 100).toFixed(2)}`;
}

function fmtPct(rate: number): string {
  return `${(rate * 100).toFixed(1)}%`;
}

function fmtCount(n: number): string {
  return n.toLocaleString();
}

/** Slice an ISO ``YYYY-MM-DD`` to ``MM-DD`` for compact axis ticks. */
function shortDay(day: string): string {
  return day.slice(5);
}

function _toSpendPoints(snap: KpiSnapshot): KpiChartPoint[] {
  return snap.or_spend_30d_series.map((p) => ({
    x: shortDay(p.day),
    y: p.cents ?? 0,
  }));
}

function _toSignupPoints(snap: KpiSnapshot): KpiChartPoint[] {
  return snap.signups_30d_series.map((p) => ({
    x: shortDay(p.day),
    y: p.count ?? 0,
  }));
}

export function KpisPanel(): React.ReactElement {
  const t = useTranslations("admin.kpis");
  const tErr = useTranslations("admin.errors");
  const { data, isLoading, isError, error, refetch } = useKpis();

  if (isLoading) {
    return <p className="text-sm text-muted-foreground">…</p>;
  }
  if (isError || !data) {
    // MT-961: surface a red banner with the HTTP status so a future
    // regression (500 from a SQL bug, 403 from a stripped GRANT, …)
    // is impossible to mistake for a quiet empty page. The
    // ``AdminFetchError`` carries the response status; fall back to
    // the generic copy for non-HTTP errors (network drop, parse fail).
    const status = error instanceof AdminFetchError ? error.status : null;
    const banner = status
      ? tErr("load_failed_with_status", { status })
      : tErr("load_failed");
    return (
      <section
        role="alert"
        className="rounded-md border border-destructive/40 bg-destructive/10 p-4 text-sm"
      >
        <p className="font-medium text-destructive">{banner}</p>
        {error?.message ? (
          <p className="mt-1 text-xs text-destructive/80">{error.message}</p>
        ) : null}
        <button
          type="button"
          onClick={() => {
            void refetch();
          }}
          className="mt-2 rounded border border-destructive/40 px-2 py-1 text-xs text-destructive hover:bg-destructive/20"
        >
          {tErr("retry")}
        </button>
      </section>
    );
  }

  const cards = [
    {
      label: t("card_mau"),
      value: fmtCount(data.mau),
      hint: t("card_mau_hint"),
    },
    {
      label: t("card_paid_users"),
      value: fmtCount(data.paid_users),
      hint: t("card_paid_users_hint"),
    },
    {
      label: t("card_mrr"),
      value: fmtCents(data.mrr_cents),
      hint: t("card_mrr_hint"),
    },
    {
      label: t("card_or_spend_24h"),
      value: fmtCents(data.or_spend_24h_cents),
      hint: t("card_or_spend_24h_hint"),
    },
    {
      label: t("card_drain"),
      value: fmtCount(data.drain_24h),
      hint: t("card_drain_hint"),
    },
    {
      label: t("card_conversion"),
      value: fmtPct(data.free_to_paid_30d),
      hint: t("card_conversion_hint", {
        paid: data.signups_30d_paid,
        total: data.signups_30d_total,
      }),
    },
  ];

  const spendPoints = _toSpendPoints(data);
  const signupPoints = _toSignupPoints(data);

  return (
    <section className="space-y-6">
      <header>
        <h2 className="text-lg font-medium">{t("title")}</h2>
        <p className="text-sm text-muted-foreground">
          {t("subtitle", { window: data.window_days })}
        </p>
      </header>

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-3">
        {cards.map((c) => (
          <KpiCard
            key={c.label}
            label={c.label}
            value={c.value}
            hint={c.hint}
          />
        ))}
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>{t("chart_or_spend_title")}</CardTitle>
          </CardHeader>
          <CardContent>
            <KpiLineChart
              data={spendPoints}
              label={t("chart_or_spend_label")}
              format={fmtCents}
            />
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>{t("chart_signups_title")}</CardTitle>
          </CardHeader>
          <CardContent>
            <KpiLineChart
              data={signupPoints}
              label={t("chart_signups_label")}
              format={fmtCount}
            />
          </CardContent>
        </Card>
      </div>
    </section>
  );
}
