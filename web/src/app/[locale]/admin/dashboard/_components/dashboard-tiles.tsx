/* Six tiles: MRR, paying users, churn, wallet float, OR cost (actual,
 * charged, margin). Loading + error states inline. */
"use client";

import { useTranslations } from "next-intl";

import { useDashboard } from "@/lib/admin";

function fmtCents(cents: number): string {
  return `$${(cents / 100).toFixed(2)}`;
}

function fmtPct(rate: number): string {
  return `${(rate * 100).toFixed(1)}%`;
}

export function DashboardTiles(): React.ReactElement {
  const t = useTranslations("admin.dashboard");
  const tErr = useTranslations("admin.errors");
  const { data, isLoading, isError } = useDashboard(30);

  if (isLoading) {
    return <p className="text-sm text-muted-foreground">…</p>;
  }
  if (isError || !data) {
    return <p className="text-sm text-destructive">{tErr("load_failed")}</p>;
  }
  const tiles: { label: string; value: string }[] = [
    { label: t("tile_mrr"), value: fmtCents(data.mrr_cents) },
    { label: t("tile_paying_users"), value: String(data.paying_users) },
    { label: t("tile_churn"), value: fmtPct(data.churn_rate_30d) },
    { label: t("tile_wallet_float"), value: fmtCents(data.wallet_float_cents) },
    { label: t("tile_or_cost_actual"), value: fmtCents(data.or_cost_cents_actual) },
    { label: t("tile_or_cost_charged"), value: fmtCents(data.or_cost_cents_charged) },
    { label: t("tile_implied_margin"), value: fmtCents(data.implied_margin_cents) },
  ];
  return (
    <section className="space-y-4">
      <header>
        <h2 className="text-lg font-medium">{t("title")}</h2>
        <p className="text-sm text-muted-foreground">
          {t("subtitle", { window: data.window_days })}
        </p>
      </header>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
        {tiles.map((tile) => (
          <div
            key={tile.label}
            className="rounded-md border border-border bg-card px-4 py-3"
          >
            <div className="text-xs text-muted-foreground">{tile.label}</div>
            <div className="mt-1 text-xl font-semibold tabular-nums">
              {tile.value}
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
