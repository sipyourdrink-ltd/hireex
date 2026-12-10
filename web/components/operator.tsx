"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  CircleAlert,
  CircleCheck,
  Database,
  HardDrive,
  RefreshCw,
  ServerCog,
  Timer,
} from "lucide-react";

import laneCopy from "@/messages/lanes/operator.json";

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
import { EmptyState } from "@/components/ui/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDate, localePath, type Locale, type MessageValues } from "@/i18n";
import { cadenceLabel, runLabel } from "@/lib/agent-refinement";
import { useAccount } from "@/lib/account";
import { API_BASE } from "@/lib/api-base";

const POLL_MS = 20_000;

type LaneKey = keyof (typeof laneCopy)["en"];

/**
 * New copy ships in a lane catalog until the coordinator merges it into
 * messages/{en,ru,he}.json; this reads the lane directly so nothing is missing.
 */
function tc(locale: Locale, key: LaneKey, values: MessageValues = {}): string {
  const catalog = laneCopy[locale] as Partial<Record<LaneKey, string>>;
  const template = catalog[key] ?? laneCopy.en[key];
  return template.replace(/\{(\w+)\}/g, (_match, name: string) =>
    String(values[name] ?? ""),
  );
}

const POLICY_ALIASES: Record<string, string> = {
  feedback_entries: "feedback",
  onboarding_drafts: "onboarding_draft",
};

function policyLabel(locale: Locale, policy: string): string {
  const canonical = POLICY_ALIASES[policy] ?? policy;
  const key = `operator.policy.${canonical}` as LaneKey;
  return Object.prototype.hasOwnProperty.call(laneCopy.en, key)
    ? tc(locale, key)
    : policy;
}

class ApiError extends Error {
  readonly status: number;

  constructor(status: number) {
    super(`request failed with ${status}`);
    this.status = status;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

async function fetchJson(path: string, init: RequestInit = {}): Promise<unknown> {
  const headers = new Headers(init.headers);
  if (init.body !== undefined) {
    headers.set("content-type", "application/json");
  }
  const response = await fetch(`${API_BASE}${path}`, {
    cache: "no-store",
    ...init,
    headers,
  });
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) {
    throw new ApiError(response.status);
  }
  return body;
}

/* --------------------------------------------------------------- payloads */

type HealthState = "ok" | "degraded" | "unavailable" | "unconfigured" | "unknown";

type HealthCheck = {
  state: HealthState;
  code: string;
  configured: boolean | null;
  detail: string | null;
};

type RunSummary = {
  id: string;
  status: string;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  finished_at: string | null;
  wall_seconds: number;
  network_calls: number;
  tokens: number;
};

type ScheduleSummary = {
  enabled: boolean;
  interval_seconds: number;
  next_run_at: string | null;
  last_run_at: string | null;
};

type RetentionWindow = {
  policy: string;
  amount: number;
  unit: "days" | "hours" | "entries";
  enforced: boolean;
};

type MaintenanceRun = {
  run_id: string;
  started_at: string;
  finished_at: string;
  dry_run: boolean;
  removed: Record<string, number>;
  errors: Record<string, string>;
  retained: string[];
};

type MaintenanceView = {
  windows: RetentionWindow[];
  runs: MaintenanceRun[];
  last_run_at: string | null;
};

type OperatorStatus = {
  checked_at: string;
  mode: "lite" | "authenticated";
  health: {
    database: HealthCheck;
    redis: HealthCheck;
    model: HealthCheck;
    static_export: HealthCheck;
    discovery_job: HealthCheck;
  };
  current_run: RunSummary | null;
  last_failed_run: RunSummary | null;
  discovery_schedule: ScheduleSummary | null;
  maintenance: MaintenanceView;
};

const HEALTH_STATES: readonly HealthState[] = [
  "ok",
  "degraded",
  "unavailable",
  "unconfigured",
  "unknown",
];

function asState(value: unknown): HealthState {
  return HEALTH_STATES.includes(value as HealthState) ? (value as HealthState) : "unknown";
}

function parseCheck(value: unknown): HealthCheck | null {
  if (!isRecord(value) || typeof value.code !== "string") {
    return null;
  }
  return {
    state: asState(value.state),
    code: value.code,
    configured: typeof value.configured === "boolean" ? value.configured : null,
    detail: typeof value.detail === "string" && value.detail ? value.detail : null,
  };
}

function parseRun(value: unknown): RunSummary | null {
  if (
    !isRecord(value) ||
    typeof value.id !== "string" ||
    typeof value.status !== "string" ||
    typeof value.created_at !== "string"
  ) {
    return null;
  }
  return {
    id: value.id,
    status: value.status,
    created_at: value.created_at,
    updated_at: typeof value.updated_at === "string" ? value.updated_at : value.created_at,
    started_at: typeof value.started_at === "string" ? value.started_at : null,
    finished_at: typeof value.finished_at === "string" ? value.finished_at : null,
    wall_seconds: Number(value.wall_seconds) || 0,
    network_calls: Number(value.network_calls) || 0,
    tokens: Number(value.tokens) || 0,
  };
}

function parseWindow(value: unknown): RetentionWindow | null {
  if (
    !isRecord(value) ||
    typeof value.policy !== "string" ||
    typeof value.amount !== "number" ||
    (value.unit !== "days" && value.unit !== "hours" && value.unit !== "entries")
  ) {
    return null;
  }
  return {
    policy: value.policy,
    amount: value.amount,
    unit: value.unit,
    enforced: value.enforced === true,
  };
}

function numericMap(value: unknown): Record<string, number> {
  const result: Record<string, number> = {};
  if (!isRecord(value)) {
    return result;
  }
  for (const [key, item] of Object.entries(value)) {
    if (typeof item === "number") {
      result[key] = item;
    }
  }
  return result;
}

function stringMap(value: unknown): Record<string, string> {
  const result: Record<string, string> = {};
  if (!isRecord(value)) {
    return result;
  }
  for (const [key, item] of Object.entries(value)) {
    if (typeof item === "string") {
      result[key] = item;
    }
  }
  return result;
}

function parseMaintenanceRun(value: unknown): MaintenanceRun | null {
  if (
    !isRecord(value) ||
    typeof value.run_id !== "string" ||
    typeof value.started_at !== "string" ||
    typeof value.finished_at !== "string"
  ) {
    return null;
  }
  return {
    run_id: value.run_id,
    started_at: value.started_at,
    finished_at: value.finished_at,
    dry_run: value.dry_run === true,
    removed: numericMap(value.removed),
    errors: stringMap(value.errors),
    retained: Array.isArray(value.retained)
      ? value.retained.filter((item): item is string => typeof item === "string")
      : [],
  };
}

function parseMaintenance(value: unknown): MaintenanceView | null {
  if (!isRecord(value) || !Array.isArray(value.windows) || !Array.isArray(value.runs)) {
    return null;
  }
  return {
    windows: value.windows
      .map(parseWindow)
      .filter((item): item is RetentionWindow => item !== null),
    runs: value.runs
      .map(parseMaintenanceRun)
      .filter((item): item is MaintenanceRun => item !== null),
    last_run_at: typeof value.last_run_at === "string" ? value.last_run_at : null,
  };
}

function parseStatus(value: unknown): OperatorStatus | null {
  if (!isRecord(value) || !isRecord(value.health)) {
    return null;
  }
  const health = value.health;
  const database = parseCheck(health.database);
  const redis = parseCheck(health.redis);
  const model = parseCheck(health.model);
  const staticExport = parseCheck(health.static_export);
  const discoveryJob = parseCheck(health.discovery_job);
  const maintenance = parseMaintenance(value.maintenance);
  if (!database || !redis || !model || !staticExport || !discoveryJob || !maintenance) {
    return null;
  }
  const schedule = isRecord(value.discovery_schedule)
    ? {
        enabled: value.discovery_schedule.enabled === true,
        interval_seconds: Number(value.discovery_schedule.interval_seconds) || 0,
        next_run_at:
          typeof value.discovery_schedule.next_run_at === "string"
            ? value.discovery_schedule.next_run_at
            : null,
        last_run_at:
          typeof value.discovery_schedule.last_run_at === "string"
            ? value.discovery_schedule.last_run_at
            : null,
      }
    : null;
  return {
    checked_at: typeof value.checked_at === "string" ? value.checked_at : "",
    mode: value.mode === "authenticated" ? "authenticated" : "lite",
    health: {
      database,
      redis,
      model,
      static_export: staticExport,
      discovery_job: discoveryJob,
    },
    current_run: parseRun(value.current_run),
    last_failed_run: parseRun(value.last_failed_run),
    discovery_schedule: schedule,
    maintenance,
  };
}

function parseRunResponse(value: unknown): { run: MaintenanceRun; maintenance: MaintenanceView } | null {
  if (!isRecord(value)) {
    return null;
  }
  const run = parseMaintenanceRun(value.run);
  const maintenance = parseMaintenance(value.maintenance);
  if (!run || !maintenance) {
    return null;
  }
  return { run, maintenance };
}

/* ------------------------------------------------------------------- copy */

function stateLabel(locale: Locale, state: HealthState): string {
  return tc(locale, `operator.state.${state}` as LaneKey);
}

function stateVariant(state: HealthState): "default" | "secondary" | "destructive" | "outline" {
  if (state === "ok") return "secondary";
  if (state === "unavailable") return "destructive";
  if (state === "unknown") return "outline";
  return "secondary";
}

function windowLabel(locale: Locale, window: RetentionWindow): string {
  return tc(locale, `operator.window.${window.unit}` as LaneKey, { count: window.amount });
}

function dateLabel(locale: Locale, iso: string | null): string {
  if (!iso) return tc(locale, "operator.history.none");
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return tc(locale, "operator.history.none");
  return formatDate(locale, parsed, { dateStyle: "medium", timeStyle: "short" });
}

function removedEntries(run: MaintenanceRun): [string, number][] {
  return Object.entries(run.removed);
}

function removedTotal(run: MaintenanceRun): number {
  return removedEntries(run).reduce((sum, [, count]) => sum + count, 0);
}

function removedBreakdown(locale: Locale, run: MaintenanceRun): string {
  return removedEntries(run)
    .map(([policy, count]) => `${policyLabel(locale, policy)} ${count}`)
    .join(", ");
}

/* ------------------------------------------------------------------ views */

type HealthCard = {
  id: string;
  labelKey: LaneKey;
  check: HealthCheck;
  icon: typeof Database;
};

function noteFor(check: HealthCheck): LaneKey | null {
  if (check.code === "configured_not_probed") return "operator.redis.notProbed";
  if (check.code === "model_not_configured") return "operator.model.notConfigured";
  if (check.code === "export_missing") return "operator.static.missing";
  return null;
}

function HealthItem({ locale, card }: { locale: Locale; card: HealthCard }) {
  const Icon = card.icon;
  const noteKey = noteFor(card.check);
  const note = noteKey ? tc(locale, noteKey) : null;
  return (
    <li
      className="agent-health-row"
      data-health={card.check.state}
      data-testid={`operator-health-${card.id}`}
    >
      <span className="mt-0.5 text-muted-foreground">
        <Icon aria-hidden className="size-4" />
      </span>
      <div className="grid gap-1">
        <span className="text-sm font-medium">{tc(locale, card.labelKey)}</span>
        <span className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          <Badge variant={stateVariant(card.check.state)}>
            {stateLabel(locale, card.check.state)}
          </Badge>
          {card.check.detail ? <span className="font-mono">{card.check.detail}</span> : null}
          {noteKey === "operator.model.notConfigured" ? (
            <Link className="agent-link" href={localePath(locale, "/settings?tab=ai")}>
              {note}
            </Link>
          ) : note ? <span>{note}</span> : null}
        </span>
      </div>
    </li>
  );
}

function RunDetails({ locale, run }: { locale: Locale; run: RunSummary }) {
  return (
    <dl className="agent-run-summary">
      <div>
        <dt className="text-xs text-muted-foreground">{tc(locale, "operator.discovery.started")}</dt>
        <dd>{dateLabel(locale, run.started_at)}</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">{tc(locale, "operator.discovery.finished")}</dt>
        <dd>{dateLabel(locale, run.finished_at)}</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">{tc(locale, "operator.discovery.network")}</dt>
        <dd>{run.network_calls}</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">{tc(locale, "operator.discovery.tokens")}</dt>
        <dd>{run.tokens}</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">{tc(locale, "operator.discovery.wall")}</dt>
        <dd>{new Intl.NumberFormat(locale, { style: "unit", unit: "second" }).format(Math.round(run.wall_seconds))}</dd>
      </div>
    </dl>
  );
}

function StatusPage({ locale }: { locale: Locale }) {
  const account = useAccount();
  const [status, setStatus] = useState<OperatorStatus | null>(null);
  const [stale, setStale] = useState(false);
  const [loadState, setLoadState] = useState<"loading" | "ready" | "error">("loading");
  const [reloadToken, setReloadToken] = useState(0);
  const [runState, setRunState] = useState<"idle" | "running" | "error">("idle");
  const [lastRun, setLastRun] = useState<MaintenanceRun | null>(null);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    let timer: ReturnType<typeof setInterval> | undefined;

    const load = async () => {
      try {
        const body = await fetchJson("/operator/status", { signal: controller.signal });
        const parsed = parseStatus(body);
        if (!parsed) {
          throw new Error("malformed operator status");
        }
        if (cancelled) return;
        setStatus(parsed);
        setStale(false);
        setLoadState("ready");
      } catch {
        if (cancelled || controller.signal.aborted) return;
        setStale(true);
        setLoadState((previous) => (previous === "ready" ? "ready" : "error"));
      }
    };

    const stop = () => {
      if (timer !== undefined) {
        clearInterval(timer);
        timer = undefined;
      }
    };
    const start = () => {
      stop();
      if (document.visibilityState === "visible") {
        timer = setInterval(load, POLL_MS);
      }
    };
    const onVisibility = () => {
      if (document.visibilityState === "visible") {
        void load();
        start();
      } else {
        stop();
      }
    };

    void load();
    start();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      cancelled = true;
      controller.abort();
      stop();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [reloadToken]);

  const runNow = useCallback(async () => {
    setLastRun(null);
    setRunState("running");
    try {
      const body = await fetchJson("/operator/maintenance/run", { method: "POST" });
      const parsed = parseRunResponse(body);
      if (!parsed) {
        throw new Error("malformed maintenance response");
      }
      if (!mounted.current) return;
      setLastRun(parsed.run);
      setStatus((previous) =>
        previous ? { ...previous, maintenance: parsed.maintenance } : previous,
      );
      setRunState("idle");
    } catch {
      if (!mounted.current) return;
      setRunState("error");
    }
  }, []);

  const healthCards = useMemo<HealthCard[]>(() => {
    if (!status) return [];
    const cards: HealthCard[] = [
      {
        id: "database",
        labelKey: "operator.health.database",
        check: status.health.database,
        icon: Database,
      },
      {
        id: "redis",
        labelKey: "operator.health.redis",
        check: status.health.redis,
        icon: ServerCog,
      },
      {
        id: "model",
        labelKey: "operator.health.model",
        check: status.health.model,
        icon: Activity,
      },
      {
        id: "static",
        labelKey: "operator.health.static",
        check: status.health.static_export,
        icon: HardDrive,
      },
      {
        id: "job",
        labelKey: "operator.health.discoveryJob",
        check: status.health.discovery_job,
        icon: Timer,
      },
    ];
    const priority: Record<HealthState, number> = {
      unavailable: 0, degraded: 1, unconfigured: 2, unknown: 3, ok: 4,
    };
    return cards.sort((a, b) => priority[a.check.state] - priority[b.check.state]);
  }, [status]);

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, "/operator")}
    >
      <div className="agent-surface" data-testid="operator-page">
        <header className="grid gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-2xl font-semibold tracking-tight">{tc(locale, "operator.title")}</h1>
            {status ? (
              <Badge variant="outline">
                {status.mode === "lite" ? "Lite" : tc(locale, "operator.mode.authenticated")}
              </Badge>
            ) : null}
          </div>
          <p className="max-w-prose text-sm text-muted-foreground">{tc(locale, "operator.lede")}</p>
          <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
            {status ? (
              <span>{tc(locale, "operator.checkedAt", { when: dateLabel(locale, status.checked_at) })}</span>
            ) : null}
            <Button
              variant="ghost"
              size="sm"
              type="button"
              onClick={() => setReloadToken((token) => token + 1)}
              disabled={loadState === "loading"}
            >
              <RefreshCw aria-hidden className="size-4" />
              {tc(locale, "operator.refresh")}
            </Button>
          </div>
          {status && stale ? (
            <p role="status" className="text-sm text-destructive">{tc(locale, "operator.stale")}</p>
          ) : null}
        </header>

        {loadState === "loading" && !status ? (
          <Skeleton className="h-72 w-full" aria-label={tc(locale, "operator.loading")} />
        ) : null}

        {loadState === "error" && !status ? (
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <CircleAlert aria-hidden className="size-4 text-destructive" />
                {tc(locale, "operator.loadErrorTitle")}
              </CardTitle>
              <CardDescription>{tc(locale, "operator.loadErrorBody")}</CardDescription>
            </CardHeader>
            <CardContent>
              <Button type="button" onClick={() => setReloadToken((token) => token + 1)}>
                {tc(locale, "operator.retry")}
              </Button>
            </CardContent>
          </Card>
        ) : null}

        {status ? (
          <>
            <Card>
              <CardHeader>
                <CardTitle>{tc(locale, "operator.healthTitle")}</CardTitle>
                <CardDescription>{tc(locale, "operator.healthDescription")}</CardDescription>
              </CardHeader>
              <CardContent>
                <ul
                  className="agent-health-list"
                  data-testid="operator-health"
                >
                  {healthCards.map((card) => (
                    <HealthItem key={card.id} locale={locale} card={card} />
                  ))}
                </ul>
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle>{tc(locale, "operator.discoveryTitle")}</CardTitle>
                <CardDescription>{tc(locale, "operator.discoveryDescription")}</CardDescription>
              </CardHeader>
              <CardContent className="grid gap-4" data-testid="operator-discovery">
                {status.current_run ? (
                  <div className="grid gap-2">
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-medium">
                        {tc(locale, "operator.discovery.current")}
                      </span>
                      <Badge variant="secondary">{runLabel(locale, status.current_run.status)}</Badge>
                    </div>
                    <details className="agent-disclosure">
                      <summary>{tc(locale, "operator.discovery.details")}</summary>
                      <RunDetails locale={locale} run={status.current_run} />
                    </details>
                  </div>
                ) : (
                  <EmptyState
                    icon={Activity}
                    title={tc(locale, "operator.discovery.none")}
                    description={tc(locale, "operator.discovery.noneBody")}
                  />
                )}

                <div className="grid gap-1 text-sm">
                  <span className="text-xs text-muted-foreground">
                    {tc(locale, "operator.discovery.schedule")}
                  </span>
                  <span>
                    {status.discovery_schedule === null
                      ? tc(locale, "operator.discovery.scheduleUnknown")
                      : status.discovery_schedule.enabled
                        ? tc(locale, "operator.discovery.scheduleOn", {
                            cadence: cadenceLabel(locale, status.discovery_schedule.interval_seconds)
                              ?? tc(locale, "operator.discovery.interval", { seconds: status.discovery_schedule.interval_seconds }),
                            when: dateLabel(locale, status.discovery_schedule.next_run_at),
                          })
                        : tc(locale, "operator.discovery.scheduleOff")}
                  </span>
                </div>

                <div className="grid gap-1 text-sm" data-testid="operator-last-failure">
                  <span className="text-xs text-muted-foreground">
                    {tc(locale, "operator.discovery.lastFailed")}
                  </span>
                  {status.last_failed_run ? (
                    <span className="flex flex-wrap items-center gap-2">
                      <Badge variant="destructive">{runLabel(locale, status.last_failed_run.status)}</Badge>
                      <span>{dateLabel(locale, status.last_failed_run.finished_at)}</span>
                    </span>
                  ) : (
                    <span className="text-muted-foreground">
                      {tc(locale, "operator.discovery.noFailure")}
                    </span>
                  )}
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle>{tc(locale, "operator.maintenanceTitle")}</CardTitle>
                <CardDescription>{tc(locale, "operator.maintenanceDescription")}</CardDescription>
              </CardHeader>
              <CardContent className="grid gap-4">
                <details className="agent-disclosure" data-testid="operator-windows">
                  <summary>{tc(locale, "operator.windowsTitle")}</summary>
                  <Table>
                    <TableCaption>{tc(locale, "operator.windowsDescription")}</TableCaption>
                    <TableHeader>
                      <TableRow>
                        <TableHead>{tc(locale, "operator.window.policy")}</TableHead>
                        <TableHead>{tc(locale, "operator.window.amount")}</TableHead>
                        <TableHead>{tc(locale, "operator.window.status")}</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {status.maintenance.windows.map((window) => (
                        <TableRow key={window.policy} data-testid={`operator-window-${window.policy}`}>
                          <TableCell className="font-medium">
                            {policyLabel(locale, window.policy)}
                          </TableCell>
                          <TableCell>{windowLabel(locale, window)}</TableCell>
                          <TableCell>
                            <Badge variant={window.enforced ? "outline" : "secondary"}>
                              {window.enforced
                                ? tc(locale, "operator.window.enforced")
                                : tc(locale, "operator.window.retained")}
                            </Badge>
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </details>

                <div className="flex flex-wrap items-center gap-3">
                  <Button
                    type="button"
                    onClick={() => void runNow()}
                    disabled={runState === "running"}
                  >
                    {runState === "running"
                      ? tc(locale, "operator.running")
                      : tc(locale, "operator.runNow")}
                  </Button>
                  {lastRun ? (
                    <span className="text-xs text-muted-foreground">
                      {tc(locale, "operator.lastRunAt", {
                        when: dateLabel(locale, lastRun.finished_at),
                      })}
                    </span>
                  ) : null}
                </div>

                {runState === "error" ? (
                  <div
                    className="flex items-start gap-2 rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-sm"
                    role="alert"
                    data-testid="operator-run-error"
                  >
                    <CircleAlert aria-hidden className="mt-0.5 size-4 text-destructive" />
                    <div>
                      <p className="font-medium">{tc(locale, "operator.runFailedTitle")}</p>
                      <p className="text-muted-foreground">{tc(locale, "operator.runFailedBody")}</p>
                    </div>
                  </div>
                ) : null}

                {lastRun ? (
                  <div
                    className="grid gap-2 rounded-lg border bg-muted/40 p-3 text-sm"
                    role="status"
                    data-testid="operator-run-result"
                  >
                    <div className="flex items-center gap-2 font-medium">
                      {Object.keys(lastRun.errors).length > 0 ? (
                        <CircleAlert aria-hidden className="size-4 text-destructive" />
                      ) : (
                        <CircleCheck aria-hidden className="size-4" />
                      )}
                      {tc(locale, "operator.runResultTitle")}
                    </div>
                    <p>
                      {lastRun.dry_run ? tc(locale, "operator.history.dryRun") : removedTotal(lastRun) > 0
                        ? tc(locale, "operator.runRemoved", {
                            count: removedTotal(lastRun),
                            breakdown: removedBreakdown(locale, lastRun),
                          })
                        : tc(locale, "operator.runRemovedNone")}
                    </p>
                    {lastRun.retained.length > 0 ? (
                      <p className="text-muted-foreground">
                        {tc(locale, "operator.runRetained", {
                          tables: lastRun.retained
                            .map((table) => policyLabel(locale, table))
                            .join(", "),
                        })}
                      </p>
                    ) : null}
                    {Object.keys(lastRun.errors).length > 0 ? (
                      <p className="text-destructive" data-testid="operator-run-errors">
                        {tc(locale, "operator.runErrors", {
                          policies: Object.keys(lastRun.errors)
                            .map((policy) => policyLabel(locale, policy))
                            .join(", "),
                        })}
                      </p>
                    ) : null}
                  </div>
                ) : null}
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle>{tc(locale, "operator.historyTitle")}</CardTitle>
                <CardDescription>{tc(locale, "operator.historyDescription")}</CardDescription>
              </CardHeader>
              <CardContent data-testid="operator-history">
                {status.maintenance.runs.length === 0 ? (
                  <EmptyState
                    icon={Timer}
                    title={tc(locale, "operator.history.empty")}
                    description={tc(locale, "operator.history.emptyBody")}
                  />
                ) : (
                  <Table className="agent-responsive">
                    <TableHeader>
                      <TableRow>
                        <TableHead>{tc(locale, "operator.history.when")}</TableHead>
                        <TableHead>{tc(locale, "operator.history.removed")}</TableHead>
                        <TableHead>{tc(locale, "operator.history.errors")}</TableHead>
                        <TableHead>{tc(locale, "operator.history.retained")}</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {status.maintenance.runs.map((run) => (
                        <TableRow key={run.run_id}>
                          <TableCell data-label={tc(locale, "operator.history.when")}>{dateLabel(locale, run.finished_at)}</TableCell>
                          <TableCell data-label={tc(locale, "operator.history.removed")}>
                            {run.dry_run ? tc(locale, "operator.history.dryRun") : removedTotal(run) === 0
                              ? tc(locale, "operator.history.none")
                              : removedBreakdown(locale, run)}
                          </TableCell>
                          <TableCell data-label={tc(locale, "operator.history.errors")}>
                            {Object.keys(run.errors).length === 0
                              ? tc(locale, "operator.history.none")
                              : Object.keys(run.errors).join(", ")}
                          </TableCell>
                          <TableCell data-label={tc(locale, "operator.history.retained")}>
                            {run.retained.length === 0
                              ? tc(locale, "operator.history.none")
                              : run.retained.join(", ")}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                )}
              </CardContent>
            </Card>
          </>
        ) : null}
      </div>
    </AppShell>
  );
}

export default StatusPage;
export { StatusPage as OperatorPage };
