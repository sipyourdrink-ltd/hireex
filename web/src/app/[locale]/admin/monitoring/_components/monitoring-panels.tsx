/* MT-45 — Five diagnostic panels with traffic-light status dots.
 *
 * Layout: 2-column grid (1-column on mobile).
 * Auto-refresh: delegated to useMonitoringOverview (staleTime=0,
 * refetchInterval=30s, paused in background).
 * Status colours:
 *   ok   → emerald
 *   warn → amber
 *   crit → red/destructive
 */
"use client";

import Link from "next/link";

import { InfoChip } from "@/components/admin/InfoChip";
import {
  useAuthAlarms,
  useAuthSummary,
  useMonitoringOverview,
  usePipelineActivity,
  useSupervisorActivity,
  type SourceActivity,
  type SupervisorActivityEntry,
  type SurfaceResult,
} from "@/lib/admin";

const STATUS_DOT: Record<"ok" | "warn" | "crit", string> = {
  ok: "bg-emerald-500",
  warn: "bg-amber-400",
  crit: "bg-red-500",
};

const STATUS_RING: Record<"ok" | "warn" | "crit", string> = {
  ok: "border-emerald-600/30 bg-emerald-600/10",
  warn: "border-amber-400/30 bg-amber-400/10",
  crit: "border-red-500/30 bg-red-500/10",
};

const TITLES: Record<string, string> = {
  db: "Database",
  redis: "Redis",
  rq: "RQ / Queue",
  openrouter: "OpenRouter",
  flows: "Maintenance Flows",
};

// MT-OR-LEAK: keys/users ratio thresholds — must mirror
// ``core/admin/monitoring.py`` (_OR_RATIO_WARN / _OR_RATIO_CRIT).
const RATIO_WARN_THRESHOLD = 1.2;
const RATIO_CRIT_THRESHOLD = 1.5;

function ratioBadgeClass(ratio: number): string {
  if (ratio >= RATIO_CRIT_THRESHOLD) {
    return "bg-red-500/15 text-red-700 ring-1 ring-red-500/40";
  }
  if (ratio >= RATIO_WARN_THRESHOLD) {
    return "bg-amber-400/15 text-amber-700 ring-1 ring-amber-400/40";
  }
  return "bg-emerald-600/10 text-emerald-700 ring-1 ring-emerald-600/30";
}

function SurfaceCard({
  name,
  surface,
}: {
  name: string;
  surface: SurfaceResult;
}): React.ReactElement {
  const dot = STATUS_DOT[surface.status];
  const ring = STATUS_RING[surface.status];
  const lastChecked = new Date(surface.last_checked).toLocaleTimeString();

  // MT-OR-LEAK — only the OpenRouter surface populates this field.
  const ratio =
    typeof surface.keys_to_users_ratio === "number"
      ? surface.keys_to_users_ratio
      : null;

  return (
    <div className={`rounded-lg border px-5 py-4 ${ring}`}>
      <div className="flex items-center gap-2">
        <span
          className={`inline-block h-2.5 w-2.5 flex-shrink-0 rounded-full ${dot}`}
          aria-hidden
        />
        <h3 className="text-sm font-medium">{TITLES[name] ?? name}</h3>
        {ratio !== null && (
          <span
            className={`ml-auto rounded px-1.5 py-0.5 text-[10px] font-mono tabular-nums ${ratioBadgeClass(
              ratio,
            )}`}
            title={`keys_to_users_ratio = ${ratio.toFixed(2)} (warn ≥ ${RATIO_WARN_THRESHOLD}, crit ≥ ${RATIO_CRIT_THRESHOLD})`}
          >
            keys/users {ratio.toFixed(2)}
          </span>
        )}
      </div>
      <p className="mt-2 font-mono text-2xl font-semibold tabular-nums">
        {surface.value}
      </p>
      <p className="mt-1 text-xs text-muted-foreground line-clamp-2">
        {surface.detail}
      </p>
      <p className="mt-2 text-xs text-muted-foreground/60">
        checked {lastChecked}
      </p>
    </div>
  );
}

const SURFACE_ORDER = ["db", "redis", "rq", "openrouter", "flows"] as const;

export function MonitoringPanels(): React.ReactElement {
  const { data, isLoading, isError, dataUpdatedAt } = useMonitoringOverview();

  const updatedAt = dataUpdatedAt
    ? new Date(dataUpdatedAt).toLocaleTimeString()
    : null;

  if (isLoading && !data) {
    return (
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        {SURFACE_ORDER.map((name) => (
          <div
            key={name}
            className="h-36 animate-pulse rounded-lg border border-border bg-muted"
          />
        ))}
      </div>
    );
  }

  if (isError || !data) {
    return (
      <p className="text-sm text-destructive">
        Failed to load monitoring data. Check API connectivity.
      </p>
    );
  }

  return (
    <section className="space-y-4">
      <div className="flex items-center justify-between">
        <p className="text-xs text-muted-foreground">
          Auto-refreshes every 30s. Pauses when tab is hidden.
          <InfoChip id="monitoring.cost_canary_threshold" side="bottom" />
        </p>
        {updatedAt && (
          <p className="text-xs tabular-nums text-muted-foreground">
            Last updated: {updatedAt}
          </p>
        )}
      </div>
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        {SURFACE_ORDER.map((name) => (
          <SurfaceCard key={name} name={name} surface={data[name]} />
        ))}
        <AuthSurfaceCard />
        <SupervisorActivityCard />
      </div>
      <PipelineActivityTile />
    </section>
  );
}

// --------------------------------------------------------------------------- //
// MT-803 — Pipeline activity (per-source 48 h sparkline + 24 h totals).
// --------------------------------------------------------------------------- //

const RTF = new Intl.RelativeTimeFormat(undefined, {
  style: "short",
  numeric: "auto",
});

function relAgo(iso: string | null): string {
  if (!iso) return "—";
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return "—";
  const seconds = (t - Date.now()) / 1000;
  const abs = Math.abs(seconds);
  if (abs < 60) return RTF.format(Math.round(seconds), "second");
  if (abs < 3600) return RTF.format(Math.round(seconds / 60), "minute");
  if (abs < 86400) return RTF.format(Math.round(seconds / 3600), "hour");
  return RTF.format(Math.round(seconds / 86400), "day");
}

function PipelineActivityTile(): React.ReactElement {
  const { data, isLoading, isError } = usePipelineActivity();

  if (isLoading && !data) {
    return (
      <div className="h-40 animate-pulse rounded-lg border border-border bg-muted" />
    );
  }
  if (isError || !data) {
    return (
      <p className="text-xs text-muted-foreground">
        Pipeline activity unavailable.
      </p>
    );
  }

  if (data.sources.length === 0) {
    return (
      <div className="rounded-lg border border-border px-5 py-4">
        <h3 className="text-sm font-medium">Pipeline activity</h3>
        <p className="mt-2 text-xs text-muted-foreground">
          No inserts in the last {data.window_hours}h. Pipeline may be paused.
        </p>
      </div>
    );
  }

  return (
    <section className="space-y-3 rounded-lg border border-border px-5 py-4">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-medium">Pipeline activity</h3>
        <p className="text-[10px] uppercase tracking-wider text-muted-foreground">
          MT-803 · last {data.window_hours}h
        </p>
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        {data.sources.map((src) => (
          <SourceSparklineTile key={src.source} src={src} />
        ))}
      </div>
    </section>
  );
}

function SourceSparklineTile({ src }: { src: SourceActivity }): React.ReactElement {
  const counts = src.hourly_buckets;
  const max = Math.max(...counts, 1);
  const last24 = src.inserts_24h;

  const width = 240;
  const height = 36;
  const step = counts.length > 1 ? width / (counts.length - 1) : width;
  const points = counts
    .map((v, i) => {
      const x = i * step;
      const y = height - (v / max) * height;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
  const area = `0,${height} ${points} ${width},${height}`;
  const dim = last24 === 0;
  const stroke = dim ? "var(--chart-3)" : "var(--chart-1)";
  const fill = dim
    ? "color-mix(in hsl, var(--chart-3) 18%, transparent)"
    : "color-mix(in hsl, var(--chart-1) 18%, transparent)";

  return (
    <div
      data-zero={dim || undefined}
      className="rounded-md border border-border bg-card px-3 py-2"
    >
      <div className="flex items-baseline justify-between">
        <span className="font-mono text-xs">{src.source}</span>
        <span className="text-[10px] tabular-nums text-muted-foreground">
          {last24} / 24h
        </span>
      </div>
      <svg
        width="100%"
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        preserveAspectRatio="none"
        aria-hidden
        className="mt-1 block"
      >
        <polygon points={area} fill={fill} />
        <polyline
          fill="none"
          stroke={stroke}
          strokeWidth={1.25}
          strokeLinecap="round"
          strokeLinejoin="round"
          points={points}
        />
      </svg>
      <p className="mt-1 text-[10px] text-muted-foreground">
        last insert {relAgo(src.last_insert_at)}
      </p>
    </div>
  );
}

/* T-509 — auth-flow rollup card. Sits alongside the other surfaces;
 * traffic-light status is derived from the 5-min fail rate against the
 * fail_rate alarm threshold so a stale GoTrue surfaces here even when
 * the dedicated Auth panel is closed. */
function AuthSurfaceCard(): React.ReactElement {
  const { data: summary, isLoading: sLoading } = useAuthSummary(5 * 60);
  const { data: alarms, isLoading: aLoading } = useAuthAlarms();

  const failRate =
    typeof alarms?.state?.fail_rate?.last_value === "number"
      ? (alarms.state.fail_rate.last_value as number)
      : 0;
  const failBreached = Boolean(alarms?.state?.fail_rate?.last_breached);
  const clickBreached = Boolean(alarms?.state?.click_time?.last_breached);
  const gotrueBreached = Boolean(alarms?.state?.gotrue_5xx?.last_breached);
  const status: "ok" | "warn" | "crit" = (() => {
    if (failBreached || gotrueBreached) return "crit";
    if (clickBreached || failRate > 0.05) return "warn";
    return "ok";
  })();
  const dot = STATUS_DOT[status];
  const ring = STATUS_RING[status];

  const total = summary?.total ?? 0;
  const accepted = summary?.by_outcome?.accepted?.count ?? 0;
  const acceptedShare =
    summary?.by_outcome?.accepted?.share ?? (total > 0 ? accepted / total : 1);
  const median = summary?.median_click_time_seconds ?? null;

  return (
    <Link
      href="/admin/monitoring/auth"
      className={`block rounded-lg border px-5 py-4 transition-colors hover:opacity-90 ${ring}`}
    >
      <div className="flex items-center gap-2">
        <span
          className={`inline-block h-2.5 w-2.5 flex-shrink-0 rounded-full ${dot}`}
          aria-hidden
        />
        <h3 className="text-sm font-medium">Auth flow</h3>
        <span className="ml-auto text-[10px] uppercase tracking-wider text-muted-foreground">
          T-509
        </span>
      </div>
      <p className="mt-2 font-mono text-2xl font-semibold tabular-nums">
        {sLoading || aLoading
          ? "…"
          : `${(acceptedShare * 100).toFixed(0)}% ok`}
      </p>
      <p className="mt-1 text-xs text-muted-foreground line-clamp-2">
        {sLoading
          ? "Loading…"
          : `${total} traces / 5m · fail-rate ${(failRate * 100).toFixed(1)}%${
              median !== null
                ? ` · click-time ${Math.round(median / 60)} min`
                : ""
            }`}
      </p>
      <p className="mt-2 text-xs text-muted-foreground/60">
        Open Auth panel →
      </p>
    </Link>
  );
}

/* MT-800 — Pipeline activity (supervisor heart-beat) card.
 *
 * Reads ``maintenance_runs``-derived heart-beat ages from the supervisor
 * cycle and surfaces ``time_since_last_*_start`` / ``_exit`` per proc.
 * A frozen number IS the alert: when the supervisor task crashed
 * silently in production we lost 5 days of ingest because nothing on
 * the dashboard moved. The card colours go warn (>3x interval) /
 * crit (>10x interval) so the operator notices on a quick glance.
 *
 * Interval baselines come from the supervisor defaults
 * (``_DEFAULT_INTERVALS`` in api/supervisor.py): 1800s ingest,
 * 300s score. We treat any ``time_since_last_start`` above 3x the
 * baseline as warn and 10x as crit; the same factors apply to
 * ``time_since_last_exit``. Unknown ages render as "—".
 */
const SUPERVISOR_BASELINES_S: Record<"ingest" | "score", number> = {
  ingest: 1800,
  score: 300,
};

function supervisorStatusFor(
  ageSeconds: number | null,
  baseline: number,
): "ok" | "warn" | "crit" {
  if (ageSeconds === null) return "warn";
  if (ageSeconds > baseline * 10) return "crit";
  if (ageSeconds > baseline * 3) return "warn";
  return "ok";
}

function formatAgeSeconds(seconds: number | null): string {
  if (seconds === null) return "—";
  if (seconds < 90) return `${Math.round(seconds)}s`;
  if (seconds < 5400) return `${Math.round(seconds / 60)}m`;
  if (seconds < 60 * 60 * 48) return `${Math.round(seconds / 3600)}h`;
  return `${Math.round(seconds / 86400)}d`;
}

function SupervisorActivityCard(): React.ReactElement {
  const { data, isLoading, isError } = useSupervisorActivity();

  const procs = data?.procs ?? [];
  const worstStatus: "ok" | "warn" | "crit" = procs.reduce<
    "ok" | "warn" | "crit"
  >((acc, row) => {
    const baseline =
      SUPERVISOR_BASELINES_S[row.proc as "ingest" | "score"] ?? 1800;
    const startStatus = supervisorStatusFor(
      row.time_since_last_start_s,
      baseline,
    );
    const exitStatus = supervisorStatusFor(
      row.time_since_last_exit_s,
      baseline,
    );
    const next: "ok" | "warn" | "crit" =
      startStatus === "crit" || exitStatus === "crit"
        ? "crit"
        : startStatus === "warn" || exitStatus === "warn"
          ? "warn"
          : "ok";
    if (acc === "crit") return acc;
    if (next === "crit") return "crit";
    if (acc === "warn" || next === "warn") return "warn";
    return "ok";
  }, "ok");
  const dot = STATUS_DOT[worstStatus];
  const ring = STATUS_RING[worstStatus];

  return (
    <div className={`rounded-lg border px-5 py-4 ${ring}`}>
      <div className="flex items-center gap-2">
        <span
          className={`inline-block h-2.5 w-2.5 flex-shrink-0 rounded-full ${dot}`}
          aria-hidden
        />
        <h3 className="text-sm font-medium">Pipeline activity</h3>
        <span className="ml-auto text-[10px] uppercase tracking-wider text-muted-foreground">
          MT-800
        </span>
      </div>
      {isLoading ? (
        <p className="mt-3 font-mono text-2xl font-semibold tabular-nums">
          …
        </p>
      ) : isError ? (
        <p className="mt-3 text-xs text-destructive">
          Failed to load pipeline activity.
        </p>
      ) : (
        <ul className="mt-3 space-y-2">
          {procs.map((row) => (
            <SupervisorActivityRow key={row.proc} row={row} />
          ))}
        </ul>
      )}
      <p className="mt-2 text-xs text-muted-foreground/60">
        Frozen ages = supervisor stuck or paused. See{" "}
        <code className="font-mono text-[11px]">
          supervisor.task_dead_restarted
        </code>{" "}
        in logs.
      </p>
    </div>
  );
}

function SupervisorActivityRow({
  row,
}: {
  row: SupervisorActivityEntry;
}): React.ReactElement {
  const baseline =
    SUPERVISOR_BASELINES_S[row.proc as "ingest" | "score"] ?? 1800;
  const startStatus = supervisorStatusFor(
    row.time_since_last_start_s,
    baseline,
  );
  const exitStatus = supervisorStatusFor(
    row.time_since_last_exit_s,
    baseline,
  );
  return (
    <li className="flex items-center justify-between gap-2 text-xs">
      <span className="font-mono uppercase tracking-wider text-muted-foreground">
        {row.proc}
      </span>
      <span className="flex items-center gap-3 font-mono tabular-nums">
        <span
          className={`flex items-center gap-1 ${
            startStatus === "crit"
              ? "text-red-700"
              : startStatus === "warn"
                ? "text-amber-700"
                : "text-foreground"
          }`}
          title={`time_since_last_start (baseline ${baseline}s)`}
        >
          start {formatAgeSeconds(row.time_since_last_start_s)}
        </span>
        <span
          className={`flex items-center gap-1 ${
            exitStatus === "crit"
              ? "text-red-700"
              : exitStatus === "warn"
                ? "text-amber-700"
                : "text-foreground"
          }`}
          title={`time_since_last_exit (baseline ${baseline}s)`}
        >
          exit {formatAgeSeconds(row.time_since_last_exit_s)}
        </span>
      </span>
    </li>
  );
}
