/* MT-967 — "today" status strip on /admin/dashboard.
 *
 * Five KPI cards in a horizontal scroll on mobile (mirrors the legacy
 * local-docker dashboard at-a-glance row). Distinct from MT-872 KPIs:
 * those are 30-day metrics; these are "right now" — collected today,
 * scored today, drain backlog, p50 time-to-score, and a per-source
 * popover breakdown of today's ingest.
 *
 * Backend caches 30s, the TanStack hook polls on the same cadence.
 * On error we render the same red banner pattern as MT-961 so a SQL
 * bug or stripped GRANT cannot leak through as a silent empty.
 */
"use client";

import { useTranslations } from "next-intl";

import { KpiCard } from "@/components/kpis/kpi-card";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import {
  AdminFetchError,
  useTodaySnapshot,
  type TodaySnapshot,
} from "@/lib/admin";

function fmtCount(n: number): string {
  return n.toLocaleString();
}

/** Render seconds as ``Ns`` / ``Nm`` / ``Nh`` so the card stays compact. */
function fmtDuration(seconds: number | null): string {
  if (seconds == null) return "—";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)}m`;
  return `${(seconds / 3600).toFixed(1)}h`;
}

function _SourceBreakdownPopover({
  data,
  triggerLabel,
  emptyLabel,
}: {
  data: TodaySnapshot;
  triggerLabel: string;
  emptyLabel: string;
}): React.ReactElement {
  const entries = Object.entries(data.by_source).sort(
    ([, a], [, b]) => b - a,
  );
  return (
    <Popover>
      <PopoverTrigger
        className="text-xs text-muted-foreground underline-offset-2 hover:underline"
        type="button"
      >
        {triggerLabel}
      </PopoverTrigger>
      <PopoverContent className="w-56 p-3 text-xs" align="start">
        {entries.length === 0 ? (
          <p className="text-muted-foreground">{emptyLabel}</p>
        ) : (
          <ul className="space-y-1">
            {entries.map(([source, n]) => (
              <li
                key={source}
                className="flex items-center justify-between gap-3"
              >
                <span className="truncate text-muted-foreground">
                  {source}
                </span>
                <span className="tabular-nums font-medium">{fmtCount(n)}</span>
              </li>
            ))}
          </ul>
        )}
      </PopoverContent>
    </Popover>
  );
}

export function TodayStrip(): React.ReactElement {
  const t = useTranslations("admin.dashboard");
  const tErr = useTranslations("admin.errors");
  const { data, isLoading, isError, error, refetch } = useTodaySnapshot();

  if (isLoading) {
    return <p className="text-sm text-muted-foreground">…</p>;
  }
  if (isError || !data) {
    const status = error instanceof AdminFetchError ? error.status : null;
    const banner = status
      ? tErr("load_failed_with_status", { status })
      : tErr("load_failed");
    return (
      <section
        role="alert"
        className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm"
      >
        <p className="font-medium text-destructive">{banner}</p>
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

  const cards: { key: string; label: string; value: string; hint?: React.ReactNode }[] = [
    {
      key: "collected",
      label: t("today_collected"),
      value: fmtCount(data.collected_today),
      hint: (
        <_SourceBreakdownPopover
          data={data}
          triggerLabel={t("today_by_source")}
          emptyLabel={t("today_by_source_empty")}
        />
      ),
    },
    {
      key: "scored",
      label: t("today_scored"),
      value: fmtCount(data.scored_today),
    },
    {
      key: "backlog",
      label: t("today_backlog"),
      value: fmtCount(data.drain_backlog),
    },
    {
      key: "p50",
      label: t("today_p50"),
      value: fmtDuration(data.time_to_score_p50_seconds),
    },
    {
      key: "ratio",
      label: t("today_ratio"),
      value:
        data.collected_today > 0
          ? `${Math.round(
              (data.scored_today / Math.max(data.collected_today, 1)) * 100,
            )}%`
          : "—",
    },
  ];

  return (
    <section aria-label={t("today_aria")} className="space-y-2">
      <h3 className="text-sm font-medium text-muted-foreground">
        {t("today_title")}
      </h3>
      <div className="-mx-2 flex snap-x gap-3 overflow-x-auto px-2 pb-2 sm:mx-0 sm:grid sm:grid-cols-3 sm:overflow-visible sm:px-0 sm:pb-0 lg:grid-cols-5">
        {cards.map((c) => (
          <div
            key={c.key}
            className="min-w-[10rem] shrink-0 snap-start sm:min-w-0"
          >
            <KpiCard label={c.label} value={c.value} hint={c.hint} />
          </div>
        ))}
      </div>
    </section>
  );
}
