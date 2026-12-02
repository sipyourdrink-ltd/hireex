/* T-509 — Auth-flow telemetry panel.
 *
 * Layout (top → bottom):
 *   - Header with replay button + last-update timestamp.
 *   - Sparkline of trace count for the last 60 minutes.
 *   - Outcome rollup (24-h rolling) — bucket counts + fail share bars.
 *   - Alarm cards (fail-rate / click-time / gotrue 5xx) with thresholds.
 *   - Recent-traces table — one row per auth_trace_id with timeline.
 *
 * No third-party dashboards; every chart is plain HTML/SVG. The page
 * auto-refreshes every 15-30s on visible tab and pauses in background
 * via TanStack `refetchIntervalInBackground: false`. */
"use client";

import { useState } from "react";

import {
  useAuthAlarms,
  useAuthEvents,
  useAuthReplay,
  useAuthSparkline,
  useAuthSummary,
  type AuthEventRow,
} from "@/lib/admin";

const OUTCOME_ORDER = [
  "accepted",
  "rate_limited",
  "gotrue_5xx",
  "gotrue_4xx",
  "token_expired",
  "state_mismatch",
  "cookie_invalid",
  "transport_error",
  "unknown",
] as const;

const OUTCOME_COLOUR: Record<string, string> = {
  accepted: "bg-emerald-500",
  rate_limited: "bg-amber-400",
  gotrue_5xx: "bg-red-500",
  gotrue_4xx: "bg-red-400",
  token_expired: "bg-amber-500",
  state_mismatch: "bg-orange-500",
  cookie_invalid: "bg-orange-400",
  transport_error: "bg-red-600",
  unknown: "bg-zinc-500",
};

function formatPercent(share: number): string {
  return `${(share * 100).toFixed(1)}%`;
}

function formatMs(ms: number | null): string {
  if (ms === null) return "—";
  if (ms < 1000) return `${ms.toFixed(0)}ms`;
  return `${(ms / 1000).toFixed(2)}s`;
}

function formatSeconds(s: number | null): string {
  if (s === null) return "—";
  if (s < 60) return `${s.toFixed(0)}s`;
  return `${(s / 60).toFixed(1)} min`;
}

export function AuthMonitoringPanel(): React.ReactElement {
  return (
    <section className="space-y-6">
      <ReplayHeader />
      <SparklineCard />
      <OutcomeRollupCard />
      <AlarmsCard />
      <RecentTracesCard />
    </section>
  );
}

// ---------------------------------------------------------------------------
// Replay button + global header
// ---------------------------------------------------------------------------

function ReplayHeader(): React.ReactElement {
  const replay = useAuthReplay();
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-muted/30 px-4 py-3">
      <div>
        <p className="text-sm font-medium">Synthetic smoke check</p>
        <p className="text-xs text-muted-foreground">
          Fires a synthetic auth.login + auth.callback pair. Useful for
          “is the auth pipe alive?” without involving a real user.
        </p>
      </div>
      <button
        type="button"
        disabled={replay.isPending}
        onClick={() => replay.mutate()}
        className="rounded-md bg-foreground px-3 py-1.5 text-sm font-medium text-background hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
      >
        {replay.isPending ? "Firing…" : "Replay synthetic flow"}
      </button>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Sparkline (60 buckets)
// ---------------------------------------------------------------------------

function SparklineCard(): React.ReactElement {
  const { data, isLoading } = useAuthSparkline();
  const buckets = data?.buckets ?? [];
  const maxValue = buckets.length ? Math.max(...buckets, 1) : 1;
  const total = buckets.reduce((acc, n) => acc + n, 0);
  return (
    <div className="rounded-lg border border-border px-5 py-4">
      <div className="flex items-baseline justify-between">
        <h3 className="text-sm font-medium">Trace count — last 60 minutes</h3>
        <span className="font-mono text-xs text-muted-foreground tabular-nums">
          {isLoading ? "…" : `${total} total`}
        </span>
      </div>
      <div className="mt-3 flex h-16 items-end gap-[2px]">
        {(buckets.length ? buckets : Array(60).fill(0)).map((value, i) => {
          const heightPct =
            value === 0 ? 4 : Math.max(8, (value / maxValue) * 100);
          return (
            <div
              key={i}
              className={`w-full rounded-sm ${
                value === 0 ? "bg-muted" : "bg-emerald-500/60"
              }`}
              style={{ height: `${heightPct}%` }}
              title={`-${60 - i} min: ${value} traces`}
            />
          );
        })}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Outcome rollup (24-h)
// ---------------------------------------------------------------------------

function OutcomeRollupCard(): React.ReactElement {
  const { data, isLoading } = useAuthSummary(24 * 3600);
  const total = data?.total ?? 0;
  const median = data?.median_click_time_seconds ?? null;
  const buckets = data?.by_outcome ?? {};

  return (
    <div className="rounded-lg border border-border px-5 py-4">
      <div className="flex items-baseline justify-between">
        <h3 className="text-sm font-medium">
          Outcome rollup — last 24 hours
        </h3>
        <span className="font-mono text-xs text-muted-foreground tabular-nums">
          {isLoading ? "…" : `${total} flows`}
        </span>
      </div>
      <p className="mt-1 text-xs text-muted-foreground">
        Median email click-time:{" "}
        <span className="font-mono tabular-nums">
          {formatSeconds(median)}
        </span>{" "}
        — proxy for &ldquo;did the user receive the email&rdquo;.
      </p>
      <div className="mt-3 space-y-1.5">
        {OUTCOME_ORDER.map((bucket) => {
          const row = buckets[bucket] ?? { count: 0, share: 0 };
          const widthPct = Math.max(2, row.share * 100);
          return (
            <div key={bucket} className="flex items-center gap-3">
              <span className="w-32 shrink-0 font-mono text-xs">
                {bucket}
              </span>
              <div className="relative h-3 flex-1 rounded bg-muted">
                <div
                  className={`h-3 rounded ${OUTCOME_COLOUR[bucket]}`}
                  style={{ width: `${widthPct}%` }}
                />
              </div>
              <span className="w-24 shrink-0 text-right font-mono text-xs tabular-nums text-muted-foreground">
                {row.count} · {formatPercent(row.share)}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Alarm rules
// ---------------------------------------------------------------------------

function AlarmsCard(): React.ReactElement {
  const { data, isLoading } = useAuthAlarms();
  const state = data?.state ?? {};
  const rules = [
    {
      key: "fail_rate",
      title: "Fail rate > 20% over 5 min",
      formatValue: (v: number | null) =>
        v === null ? "—" : formatPercent(v),
    },
    {
      key: "click_time",
      title: "Median click-time > 30 min for 3 consecutive 5-min windows",
      formatValue: (v: number | null) =>
        v === null ? "—" : formatSeconds(v),
    },
    {
      key: "gotrue_5xx",
      title: "GoTrue /verify 5xx > 1 / minute",
      formatValue: (v: number | null) =>
        v === null ? "—" : `${v.toFixed(2)}/min`,
    },
  ] as const;

  return (
    <div className="rounded-lg border border-border px-5 py-4">
      <h3 className="text-sm font-medium">Alarms</h3>
      <p className="mt-1 text-xs text-muted-foreground">
        Pages on-call email{" "}
        <code className="rounded bg-muted px-1 py-0.5 text-[10px]">
          observability.oncall_email
        </code>{" "}
        with a 1-hour cooldown per alarm.
      </p>
      <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-3">
        {rules.map((rule) => {
          const cell =
            (state[rule.key] as Record<string, number | boolean | null>) ??
            {};
          const breached = Boolean(cell.last_breached);
          const value =
            typeof cell.last_value === "number"
              ? rule.formatValue(cell.last_value)
              : "—";
          const cooldownLeftS =
            typeof cell.cooldown_remaining_s === "number"
              ? Math.max(0, Math.round(cell.cooldown_remaining_s))
              : 0;
          return (
            <div
              key={rule.key}
              className={`rounded-md border p-3 ${
                breached
                  ? "border-red-500/40 bg-red-500/5"
                  : "border-border bg-muted/20"
              }`}
            >
              <div className="flex items-center gap-2">
                <span
                  className={`inline-block h-2 w-2 rounded-full ${
                    breached ? "bg-red-500" : "bg-emerald-500"
                  }`}
                  aria-hidden
                />
                <span className="text-xs font-medium uppercase tracking-wide">
                  {rule.key}
                </span>
              </div>
              <p className="mt-1 text-xs text-muted-foreground">
                {rule.title}
              </p>
              <p className="mt-2 font-mono text-lg tabular-nums">
                {isLoading ? "…" : value}
              </p>
              <p className="mt-1 text-[10px] text-muted-foreground/70">
                {cooldownLeftS > 0
                  ? `cooldown ${Math.round(cooldownLeftS / 60)}m`
                  : "ready to page"}
              </p>
            </div>
          );
        })}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Recent traces table
// ---------------------------------------------------------------------------

function statusColour(outcome: string | null): string {
  if (!outcome) return "text-muted-foreground";
  if (outcome === "accepted") return "text-emerald-600";
  if (
    outcome === "rate_limited" ||
    outcome === "token_expired" ||
    outcome === "state_mismatch"
  ) {
    return "text-amber-600";
  }
  return "text-red-600";
}

function RecentTracesCard(): React.ReactElement {
  const { data, isLoading } = useAuthEvents(50);
  const [expanded, setExpanded] = useState<string | null>(null);
  const rows = data?.events ?? [];
  return (
    <div className="rounded-lg border border-border">
      <div className="flex items-baseline justify-between border-b border-border px-5 py-3">
        <h3 className="text-sm font-medium">Recent traces</h3>
        <span className="font-mono text-xs text-muted-foreground tabular-nums">
          {isLoading ? "Loading…" : `${rows.length} shown`}
        </span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="bg-muted/30 text-muted-foreground">
            <tr>
              <th className="px-4 py-2 text-left font-medium">trace_id</th>
              <th className="px-4 py-2 text-left font-medium">started</th>
              <th className="px-4 py-2 text-left font-medium">outcome</th>
              <th className="px-4 py-2 text-left font-medium">last step</th>
              <th className="px-4 py-2 text-right font-medium">elapsed</th>
              <th className="px-4 py-2 text-left font-medium">email</th>
              <th className="px-4 py-2 text-left font-medium">ip</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => {
              const isOpen = expanded === row.auth_trace_id;
              return (
                <RowGroup
                  key={row.auth_trace_id}
                  row={row}
                  open={isOpen}
                  onToggle={() =>
                    setExpanded(isOpen ? null : row.auth_trace_id)
                  }
                />
              );
            })}
            {rows.length === 0 && !isLoading && (
              <tr>
                <td
                  colSpan={7}
                  className="px-4 py-8 text-center text-muted-foreground"
                >
                  No traces yet. Hit{" "}
                  <code className="rounded bg-muted px-1 py-0.5">
                    POST /auth/login
                  </code>{" "}
                  or click <em>Replay synthetic flow</em> above.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function RowGroup({
  row,
  open,
  onToggle,
}: {
  row: AuthEventRow;
  open: boolean;
  onToggle: () => void;
}): React.ReactElement {
  return (
    <>
      <tr
        onClick={onToggle}
        className="cursor-pointer border-t border-border hover:bg-muted/20"
      >
        <td className="px-4 py-2 font-mono">
          {row.auth_trace_id.slice(0, 12)}…
        </td>
        <td className="px-4 py-2 font-mono tabular-nums">
          {new Date(row.started_at).toLocaleTimeString()}
        </td>
        <td className={`px-4 py-2 font-medium ${statusColour(row.outcome)}`}>
          {row.outcome ?? "in_flight"}
        </td>
        <td className="px-4 py-2 font-mono">{row.last_event ?? "—"}</td>
        <td className="px-4 py-2 text-right font-mono tabular-nums">
          {formatMs(row.elapsed_ms)}
        </td>
        <td className="px-4 py-2 font-mono">{row.email_hash || "—"}</td>
        <td className="px-4 py-2 font-mono">{row.ip_masked || "—"}</td>
      </tr>
      {open && (
        <tr className="border-t border-border bg-muted/10">
          <td colSpan={7} className="px-4 py-3">
            <div className="space-y-1">
              {row.steps.map((step, i) => (
                <div
                  key={`${row.auth_trace_id}-${i}`}
                  className="flex items-baseline gap-3 font-mono text-[11px]"
                >
                  <span className="w-20 shrink-0 text-muted-foreground tabular-nums">
                    {new Date(step.ts).toLocaleTimeString()}
                  </span>
                  <span className="w-56 shrink-0">{step.event}</span>
                  <span className="text-muted-foreground">
                    {Object.entries(step.fields)
                      .filter(
                        ([k]) =>
                          k !== "auth_event" && k !== "auth_trace_id",
                      )
                      .map(([k, v]) => `${k}=${String(v)}`)
                      .join(" ")}
                  </span>
                </div>
              ))}
            </div>
          </td>
        </tr>
      )}
    </>
  );
}
