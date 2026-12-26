"use client";

import Link from "next/link";
import { readProfileReadiness, type ProfileReadiness } from "@/lib/profile-readiness";
import { useCallback, useEffect, useRef, useState } from "react";
import { CircleAlert, CircleCheck, Download, RefreshCw, SlidersHorizontal } from "lucide-react";

import laneCopy from "@/messages/lanes/stats.json";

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
import { formatDate, formatNumber, localePath, t, type Locale, type MessageValues } from "@/i18n";
import { isJobAction } from "@/lib/job-filters";
import { useAccount } from "@/lib/account";
import { API_BASE } from "@/lib/api-base";
import { SourceCredit } from "@/components/source-credit";

const WINDOWS = ["7d", "30d", "90d", "all"] as const;

type StatsWindow = (typeof WINDOWS)[number];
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

function hasKey(key: string): key is LaneKey {
  return Object.prototype.hasOwnProperty.call(laneCopy.en, key);
}

type SourceCount = { source: string; count: number; last_collected_at: string | null };
type ActionCount = { action: string; count: number };
type DayActivity = { day: string; first_seen: number; last_seen: number };
type ScoreReceipt = {
  job_id: string;
  title: string;
  company: string;
  source: string;
  closed?: boolean;
  url: string | null;
  score: number;
  model: string;
  provider: string;
  total_tokens: number | null;
  cost_usd: number | null;
  latency_ms: number | null;
  scored_at: string;
};
type ModelCost = {
  model: string;
  provider: string;
  count: number;
  total_tokens: number;
  cost_usd: number | null;
};
type DiscoveryRun = {
  id: string;
  status: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  network_calls: number;
  tokens_used: number;
};
type StatsPayload = {
  window: StatsWindow;
  window_start: string | null;
  generated_at: string;
  jobs: {
    total: number;
    archived: number;
    by_source: SourceCount[];
    by_action: ActionCount[];
  };
  scores: {
    scored: number;
    unscored_collected: number;
    average: number | null;
    minimum: number | null;
    maximum: number | null;
    total_tokens: number;
    total_cost_usd: number | null;
    by_model: ModelCost[];
    receipts: ScoreReceipt[];
  };
  ingest: { newest_collected_at: string | null; by_day: DayActivity[] };
  discovery_runs: DiscoveryRun[];
};

type IngestRunView = {
  accepted: number;
  exact_duplicates: number;
  invalid: number;
  requests_made: number;
  by_source: Record<string, number>;
  failures: { source: string; reason: string; refused: boolean }[];
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function asString(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function parseStats(body: unknown): StatsPayload | null {
  if (
    !isRecord(body) ||
    !isRecord(body.jobs) ||
    !isRecord(body.scores) ||
    !isRecord(body.ingest) ||
    !Array.isArray(body.discovery_runs)
  ) {
    return null;
  }
  const window = asString(body.window);
  if (window === null || !(WINDOWS as readonly string[]).includes(window)) {
    return null;
  }
  const total = asNumber(body.jobs.total);
  const archived = asNumber(body.jobs.archived);
  const scored = asNumber(body.scores.scored);
  const unscored = asNumber(body.scores.unscored_collected);
  if (total === null || archived === null || scored === null || unscored === null) {
    return null;
  }
  const bySource = Array.isArray(body.jobs.by_source)
    ? body.jobs.by_source.flatMap((entry): SourceCount[] => {
        if (!isRecord(entry)) return [];
        const source = asString(entry.source);
        const count = asNumber(entry.count);
        if (source === null || count === null) return [];
        return [{ source, count, last_collected_at: asString(entry.last_collected_at) }];
      })
    : [];
  const byAction = Array.isArray(body.jobs.by_action)
    ? body.jobs.by_action.flatMap((entry): ActionCount[] => {
        if (!isRecord(entry)) return [];
        const action = asString(entry.action);
        const count = asNumber(entry.count);
        return action !== null && count !== null ? [{ action, count }] : [];
      })
    : [];
  const byModel = Array.isArray(body.scores.by_model)
    ? body.scores.by_model.flatMap((entry): ModelCost[] => {
        if (!isRecord(entry)) return [];
        const model = asString(entry.model);
        const provider = asString(entry.provider);
        const count = asNumber(entry.count);
        const tokens = asNumber(entry.total_tokens);
        if (model === null || provider === null || count === null || tokens === null) {
          return [];
        }
        return [{ model, provider, count, total_tokens: tokens, cost_usd: asNumber(entry.cost_usd) }];
      })
    : [];
  const receipts = Array.isArray(body.scores.receipts)
    ? body.scores.receipts.flatMap((entry): ScoreReceipt[] => {
        if (!isRecord(entry)) return [];
        const jobId = asString(entry.job_id);
        const score = asNumber(entry.score);
        const model = asString(entry.model);
        const provider = asString(entry.provider);
        const scoredAt = asString(entry.scored_at);
        const title = asString(entry.title);
        const company = asString(entry.company);
        const source = asString(entry.source);
        if (
          jobId === null ||
          score === null ||
          model === null ||
          provider === null ||
          scoredAt === null ||
          title === null ||
          company === null ||
          source === null
        ) {
          return [];
        }
        return [
          {
            job_id: jobId,
            title,
            company,
            source,
            closed: entry.closed === true,
            url: asString(entry.url),
            score,
            model,
            provider,
            total_tokens: asNumber(entry.total_tokens),
            cost_usd: asNumber(entry.cost_usd),
            latency_ms: asNumber(entry.latency_ms),
            scored_at: scoredAt,
          },
        ];
      })
    : [];
  const byDay = Array.isArray(body.ingest.by_day)
    ? body.ingest.by_day.flatMap((entry): DayActivity[] => {
        if (!isRecord(entry)) return [];
        const day = asString(entry.day);
        const first = asNumber(entry.first_seen);
        const last = asNumber(entry.last_seen);
        return day !== null && first !== null && last !== null
          ? [{ day, first_seen: first, last_seen: last }]
          : [];
      })
    : [];
  const runs = body.discovery_runs.flatMap((entry): DiscoveryRun[] => {
    if (!isRecord(entry)) return [];
    const id = asString(entry.id);
    const status = asString(entry.status);
    const createdAt = asString(entry.created_at);
    const calls = asNumber(entry.network_calls);
    const tokens = asNumber(entry.tokens_used);
    if (id === null || status === null || createdAt === null || calls === null || tokens === null) {
      return [];
    }
    return [
      {
        id,
        status,
        created_at: createdAt,
        started_at: asString(entry.started_at),
        finished_at: asString(entry.finished_at),
        network_calls: calls,
        tokens_used: tokens,
      },
    ];
  });

  return {
    window: window as StatsWindow,
    window_start: asString(body.window_start),
    generated_at: asString(body.generated_at) ?? "",
    jobs: { total, archived, by_source: bySource, by_action: byAction },
    scores: {
      scored,
      unscored_collected: unscored,
      average: asNumber(body.scores.average),
      minimum: asNumber(body.scores.minimum),
      maximum: asNumber(body.scores.maximum),
      total_tokens: asNumber(body.scores.total_tokens) ?? 0,
      total_cost_usd: asNumber(body.scores.total_cost_usd),
      by_model: byModel,
      receipts,
    },
    ingest: { newest_collected_at: asString(body.ingest.newest_collected_at), by_day: byDay },
    discovery_runs: runs,
  };
}

function parseIngestRun(body: unknown): IngestRunView | null {
  if (!isRecord(body)) return null;
  const accepted = asNumber(body.accepted);
  const duplicates = asNumber(body.exact_duplicates);
  const invalid = asNumber(body.invalid);
  const requests = asNumber(body.requests_made);
  if (accepted === null || duplicates === null || invalid === null || requests === null) {
    return null;
  }
  const bySource: Record<string, number> = {};
  if (isRecord(body.by_source)) {
    for (const [source, value] of Object.entries(body.by_source)) {
      const count = asNumber(value);
      if (count !== null) bySource[source] = count;
    }
  }
  const failures = Array.isArray(body.failures)
    ? body.failures.flatMap((entry) => {
        if (!isRecord(entry)) return [];
        const source = asString(entry.source);
        const reason = asString(entry.reason);
        if (source === null || reason === null) return [];
        return [{ source, reason, refused: entry.refused === true }];
      })
    : [];
  return { accepted, exact_duplicates: duplicates, invalid, requests_made: requests, by_source: bySource, failures };
}

type LoadState =
  | { kind: "loading" }
  | { kind: "error" }
  | { kind: "ready"; data: StatsPayload };

function useStats(window: StatsWindow, reloadToken: number): LoadState {
  const key = `${window}:${reloadToken}`;
  const [result, setResult] = useState<
    { key: string; kind: "ready"; data: StatsPayload } | { key: string; kind: "error" } | null
  >(null);
  useEffect(() => {
    const controller = new AbortController();
    fetch(`${API_BASE}/stats?window=${window}`, { cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error(`stats responded ${response.status}`);
        return parseStats(await response.json());
      })
      .then((data) =>
        setResult(data ? { key, kind: "ready", data } : { key, kind: "error" }),
      )
      .catch((error: unknown) => {
        if (error instanceof Error && error.name === "AbortError") return;
        setResult({ key, kind: "error" });
      });
    return () => controller.abort();
  }, [key, window]);
  if (result === null || result.key !== key) return { kind: "loading" };
  return result.kind === "ready" ? result : { kind: "error" };
}

function when(locale: Locale, iso: string | null): string {
  if (iso === null) return tc(locale, "stats.notReported");
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? tc(locale, "stats.notReported")
    : formatDate(locale, date, { dateStyle: "medium", timeStyle: "short" });
}

function dayLabel(locale: Locale, day: string): string {
  const date = new Date(`${day}T00:00:00Z`);
  return Number.isNaN(date.getTime())
    ? day
    : formatDate(locale, date, { dateStyle: "medium", timeZone: "UTC" });
}

function count(locale: Locale, value: number | null): string {
  return value === null ? tc(locale, "stats.notReported") : formatNumber(locale, value);
}

function cost(locale: Locale, value: number | null): string {
  return value === null
    ? tc(locale, "stats.notReported")
    : formatNumber(locale, value, {
        style: "currency",
        currency: "USD",
        minimumFractionDigits: 2,
        maximumFractionDigits: 4,
      });
}

function scoreValue(locale: Locale, value: number | null): string {
  return value === null
    ? tc(locale, "stats.notReported")
    : formatNumber(locale, value, { maximumFractionDigits: 1 });
}

function actionLabel(locale: Locale, action: string): string {
  const key = `stats.action.${action}`;
  return hasKey(key) ? tc(locale, key) : action;
}

function runStatusLabel(locale: Locale, status: string): string {
  const key = `stats.run.${status}`;
  return hasKey(key) ? tc(locale, key) : status;
}

function WindowSelector({
  locale,
  value,
  onChange,
}: {
  locale: Locale;
  value: StatsWindow;
  onChange: (next: StatsWindow) => void;
}) {
  return (
    <div
      className="agent-period"
      role="group"
      aria-label={tc(locale, "stats.windowLabel")}
    >
      <span className="text-sm text-muted-foreground">{tc(locale, "stats.windowLabel")}</span>
      {WINDOWS.map((option) => (
        <Button
          key={option}
          type="button"
          size="sm"
          variant={option === value ? "secondary" : "ghost"}
          aria-pressed={option === value}
          onClick={() => onChange(option)}
        >
          {tc(locale, `stats.window.${option}` as LaneKey)}
        </Button>
      ))}
    </div>
  );
}

function Metric({
  label,
  value,
  hint,
}: {
  label: string;
  value: string;
  hint?: string;
}) {
  return (
    <div className="agent-metric">
      <dt>{label}</dt>
      <dd>{value}</dd>
      {hint ? <dd className="text-xs text-muted-foreground">{hint}</dd> : null}
    </div>
  );
}

function Loading({ locale }: { locale: Locale }) {
  return (
    <div className="grid gap-3" role="status" aria-busy="true" aria-live="polite">
      <span className="sr-only">{tc(locale, "stats.loading")}</span>
      <Skeleton className="h-24 w-full" />
      <Skeleton className="h-48 w-full" />
      <Skeleton className="h-48 w-full" />
    </div>
  );
}

function LoadError({ locale, onRetry }: { locale: Locale; onRetry: () => void }) {
  return (
    <Card role="alert" data-testid="stats-error">
      <CardHeader>
        <CardTitle>{tc(locale, "stats.loadErrorTitle")}</CardTitle>
        <CardDescription>{tc(locale, "stats.loadErrorBody")}</CardDescription>
      </CardHeader>
      <CardFooter>
        <Button onClick={onRetry} className="min-h-11">
          <RefreshCw aria-hidden />
          {tc(locale, "stats.retry")}
        </Button>
      </CardFooter>
    </Card>
  );
}

function Summary({ locale, data }: { locale: Locale; data: StatsPayload }) {
  return (
    <dl className="agent-metrics" data-testid="stats-summary">
      <Metric label={tc(locale, "stats.total")} value={count(locale, data.jobs.total)} />
      <Metric label={tc(locale, "stats.scored")} value={count(locale, data.scores.scored)} />
      <Metric
        label={tc(locale, "stats.unscored")}
        value={count(locale, data.scores.unscored_collected)}
      />
      <Metric
        label={tc(locale, "stats.averageScore")}
        value={scoreValue(locale, data.scores.average)}
        hint={data.scores.minimum !== null && data.scores.maximum !== null
          ? `${scoreValue(locale, data.scores.minimum)} – ${scoreValue(locale, data.scores.maximum)}`
          : undefined}
      />
      <Metric
        label={tc(locale, "stats.costTotal")}
        value={cost(locale, data.scores.total_cost_usd)}
      />
      <Metric
        label={tc(locale, "stats.tokensTotal")}
        value={count(locale, data.scores.total_tokens)}
      />
    </dl>
  );
}

function SourceName({ locale, source }: { locale: Locale; source: string }) {
  return (
    <Link className="agent-link" href={localePath(locale, `/jobs?source=${encodeURIComponent(source)}`)}>
      <bdi>{source}</bdi>
    </Link>
  );
}

function CountBar({ locale, value, total }: { locale: Locale; value: number; total: number }) {
  return (
    <div className="agent-count">
      {total > 0 ? (
        <span aria-hidden className="agent-count-track">
          <span style={{ inlineSize: `${Math.min(100, Math.max(0, value / total * 100))}%` }} />
        </span>
      ) : null}
      {count(locale, value)}
    </div>
  );
}

function SourcePanel({ locale, data }: { locale: Locale; data: StatsPayload }) {
  return (
    <Card data-testid="stats-source-panel">
      <CardHeader>
        <CardTitle>{tc(locale, "stats.jobsSourceTitle")}</CardTitle>
        <CardDescription>{tc(locale, "stats.jobsSourceDescription")}</CardDescription>
      </CardHeader>
      <CardContent>
        {data.jobs.by_source.length === 0 ? (
          <p className="text-sm text-muted-foreground">{tc(locale, "stats.sourceEmpty")}</p>
        ) : (
          <Table>
            <TableCaption className="sr-only">{tc(locale, "stats.jobsSourceTitle")}</TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">{tc(locale, "stats.source")}</TableHead>
                <TableHead scope="col" className="text-end">
                  {tc(locale, "stats.count")}
                </TableHead>
                <TableHead scope="col">{tc(locale, "stats.lastCollected")}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.jobs.by_source.map((row) => (
                <TableRow key={row.source}>
                  <TableCell className="font-medium"><SourceName locale={locale} source={row.source} /></TableCell>
                  <TableCell className="text-end tabular-nums">
                    <CountBar locale={locale} value={row.count} total={data.jobs.total} />
                  </TableCell>
                  <TableCell>{when(locale, row.last_collected_at)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}

function ActionPanel({ locale, data }: { locale: Locale; data: StatsPayload }) {
  return (
    <Card data-testid="stats-action-panel">
      <CardHeader>
        <CardTitle>{tc(locale, "stats.jobsActionTitle")}</CardTitle>
        <CardDescription>{tc(locale, "stats.jobsActionDescription")}</CardDescription>
      </CardHeader>
      <CardContent className="grid gap-3">
        {data.jobs.by_action.length === 0 ? (
          <p className="text-sm text-muted-foreground">{tc(locale, "stats.actionEmpty")}</p>
        ) : (
          <Table>
            <TableCaption className="sr-only">{tc(locale, "stats.jobsActionTitle")}</TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">{tc(locale, "stats.action")}</TableHead>
                <TableHead scope="col" className="text-end">
                  {tc(locale, "stats.count")}
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.jobs.by_action.map((row) => (
                <TableRow key={row.action}>
                  <TableCell className="font-medium">
                    {isJobAction(row.action) ? (
                      <Link className="agent-link" href={localePath(locale, row.action === "open"
                        ? "/jobs?action=open&closed=false" : `/jobs?action=${row.action}`)}>
                        {actionLabel(locale, row.action)}
                      </Link>
                    ) : actionLabel(locale, row.action)}
                  </TableCell>
                  <TableCell className="text-end tabular-nums">
                    <CountBar locale={locale} value={row.count} total={data.jobs.total} />
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
        <p className="text-xs text-muted-foreground">
          {tc(locale, "stats.archivedCount", { count: count(locale, data.jobs.archived) })}
        </p>
      </CardContent>
    </Card>
  );
}

function ModelPanel({ locale, data }: { locale: Locale; data: StatsPayload }) {
  return (
    <Card data-testid="stats-model-panel">
      <CardHeader>
        <CardTitle>{tc(locale, "stats.modelsTitle")}</CardTitle>
        <CardDescription>{tc(locale, "stats.modelsDescription")}</CardDescription>
      </CardHeader>
      <CardContent>
        {data.scores.by_model.length === 0 ? (
          <p className="text-sm text-muted-foreground">{tc(locale, "stats.modelsEmpty")}</p>
        ) : (
          <Table className="agent-responsive">
            <TableCaption className="sr-only">{tc(locale, "stats.modelsTitle")}</TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">{tc(locale, "stats.model")}</TableHead>
                <TableHead scope="col">{tc(locale, "stats.provider")}</TableHead>
                <TableHead scope="col" className="text-end">
                  {tc(locale, "stats.scored")}
                </TableHead>
                <TableHead scope="col" className="text-end">
                  {tc(locale, "stats.tokens")}
                </TableHead>
                <TableHead scope="col" className="text-end">
                  {tc(locale, "stats.cost")}
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.scores.by_model.map((row) => (
                <TableRow key={`${row.provider}:${row.model}`}>
                  <TableCell data-label={tc(locale, "stats.model")} className="font-medium">{row.model}</TableCell>
                  <TableCell data-label={tc(locale, "stats.provider")}>{row.provider}</TableCell>
                  <TableCell data-label={tc(locale, "stats.scored")} className="text-end tabular-nums">
                    {count(locale, row.count)}
                  </TableCell>
                  <TableCell data-label={tc(locale, "stats.tokens")} className="text-end tabular-nums">
                    {count(locale, row.total_tokens)}
                  </TableCell>
                  <TableCell data-label={tc(locale, "stats.cost")} className="text-end tabular-nums">
                    {cost(locale, row.cost_usd)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}

function ActivityPanel({ locale, data }: { locale: Locale; data: StatsPayload }) {
  return (
    <Card data-testid="stats-activity-panel">
      <CardHeader>
        <CardTitle>{tc(locale, "stats.activityTitle")}</CardTitle>
        <CardDescription>{tc(locale, "stats.activityDescription")}</CardDescription>
      </CardHeader>
      <CardContent>
        {data.ingest.by_day.length === 0 ? (
          <p className="text-sm text-muted-foreground">{tc(locale, "stats.activityEmpty")}</p>
        ) : (
          <Table>
            <TableCaption className="sr-only">{tc(locale, "stats.activityTitle")}</TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">{tc(locale, "stats.day")}</TableHead>
                <TableHead scope="col" className="text-end">
                  {tc(locale, "stats.newPostings")}
                </TableHead>
                <TableHead scope="col" className="text-end">
                  {tc(locale, "stats.seenPostings")}
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.ingest.by_day.map((row) => (
                <TableRow key={row.day}>
                  <TableCell className="font-medium">{dayLabel(locale, row.day)}</TableCell>
                  <TableCell className="text-end tabular-nums">
                    {count(locale, row.first_seen)}
                  </TableCell>
                  <TableCell className="text-end tabular-nums">
                    {count(locale, row.last_seen)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}

function RunsPanel({ locale, data }: { locale: Locale; data: StatsPayload }) {
  return (
    <Card data-testid="stats-runs-panel">
      <CardHeader>
        <CardTitle>{tc(locale, "stats.runsTitle")}</CardTitle>
        <CardDescription>{tc(locale, "stats.runsDescription")}</CardDescription>
      </CardHeader>
      <CardContent>
        {data.discovery_runs.length === 0 ? (
          <p className="text-sm text-muted-foreground">{tc(locale, "stats.runsEmpty")}</p>
        ) : (
          <Table className="agent-responsive">
            <TableCaption className="sr-only">{tc(locale, "stats.runsTitle")}</TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">{tc(locale, "stats.status")}</TableHead>
                <TableHead scope="col">{tc(locale, "stats.created")}</TableHead>
                <TableHead scope="col">{tc(locale, "stats.finished")}</TableHead>
                <TableHead scope="col" className="text-end">
                  {tc(locale, "stats.networkCalls")}
                </TableHead>
                <TableHead scope="col" className="text-end">
                  {tc(locale, "stats.tokens")}
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.discovery_runs.map((run) => (
                <TableRow key={run.id}>
                  <TableCell data-label={tc(locale, "stats.status")}>
                    <Badge variant="secondary">{runStatusLabel(locale, run.status)}</Badge>
                  </TableCell>
                  <TableCell data-label={tc(locale, "stats.created")}>{when(locale, run.created_at)}</TableCell>
                  <TableCell data-label={tc(locale, "stats.finished")}>{when(locale, run.finished_at)}</TableCell>
                  <TableCell data-label={tc(locale, "stats.networkCalls")} className="text-end tabular-nums">
                    {count(locale, run.network_calls)}
                  </TableCell>
                  <TableCell data-label={tc(locale, "stats.tokens")} className="text-end tabular-nums">
                    {count(locale, run.tokens_used)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}

function PageHeader({ locale, title, lede }: { locale: Locale; title: LaneKey; lede: LaneKey }) {
  return (
    <header className="grid gap-2">
      <h1 className="text-2xl font-semibold tracking-tight">{tc(locale, title)}</h1>
      <p className="max-w-prose text-sm text-muted-foreground">{tc(locale, lede)}</p>
    </header>
  );
}

export default function StatsPage({
  locale,
  embedded = false,
}: {
  locale: Locale;
  embedded?: boolean;
}) {
  const account = useAccount();
  const [window, setWindow] = useState<StatsWindow>("30d");
  const [reloadToken, setReloadToken] = useState(0);
  const state = useStats(window, reloadToken);

  const body = (
      <div className="agent-surface" data-testid="stats-page">
        {!embedded ? <PageHeader locale={locale} title="stats.title" lede="stats.lede" /> : null}
        <WindowSelector locale={locale} value={window} onChange={setWindow} />

        {state.kind === "loading" ? <Loading locale={locale} /> : null}
        {state.kind === "error" ? (
          <LoadError locale={locale} onRetry={() => setReloadToken((value) => value + 1)} />
        ) : null}
        {state.kind === "ready" ? (
          <>
            <p className="text-xs text-muted-foreground">
              {tc(locale, "stats.generatedAt", { when: when(locale, state.data.generated_at) })}
            </p>
            <Summary locale={locale} data={state.data} />
            <div className="agent-stat-panels">
              <SourcePanel locale={locale} data={state.data} />
              <ActionPanel locale={locale} data={state.data} />
              <ModelPanel locale={locale} data={state.data} />
              <ActivityPanel locale={locale} data={state.data} />
            </div>
            <RunsPanel locale={locale} data={state.data} />
          </>
        ) : null}
      </div>
  );

  if (embedded) {
    return body;
  }

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, "/stats")}
    >
      {body}
    </AppShell>
  );
}

type CollectState =
  | { kind: "idle" }
  | { kind: "running" }
  | { kind: "done"; view: IngestRunView }
  | { kind: "error" };

export function IngestPage({
  locale,
  embedded = false,
}: {
  locale: Locale;
  embedded?: boolean;
}) {
  const account = useAccount();
  const [window, setWindow] = useState<StatsWindow>("30d");
  const [reloadToken, setReloadToken] = useState(0);
  const state = useStats(window, reloadToken);
  const [collect, setCollect] = useState<CollectState>({ kind: "idle" });

  const runCollect = useCallback(async () => {
    setCollect({ kind: "running" });
    try {
      const response = await fetch(`${API_BASE}/ingest/run`, {
        method: "POST",
        cache: "no-store",
      });
      if (!response.ok) throw new Error(`ingest responded ${response.status}`);
      const view = parseIngestRun(await response.json());
      if (view === null) throw new Error("unexpected ingest response");
      setCollect({ kind: "done", view });
      setReloadToken((value) => value + 1);
    } catch {
      setCollect({ kind: "error" });
    }
  }, []);

  const newest = state.kind === "ready" ? state.data.ingest.newest_collected_at : null;
  const runView = collect.kind === "done" ? collect.view : null;

  const body = (
      <div className="agent-surface" data-testid="ingest-page">
        {!embedded ? <PageHeader locale={locale} title="ingest.title" lede="ingest.lede" /> : null}

        <div className="flex flex-wrap items-center justify-between gap-3">
          <WindowSelector locale={locale} value={window} onChange={setWindow} />
          <Button asChild variant="ghost" className="sm:ms-auto">
            <Link href={localePath(locale, "/settings?tab=sources")}>
              <SlidersHorizontal aria-hidden />
              {tc(locale, "ingest.manageSources")}
            </Link>
          </Button>
          <Button
            type="button"
            className="min-h-11"
            onClick={runCollect}
            disabled={collect.kind === "running" || account.status !== "ready"}
          >
            <Download aria-hidden />
            {collect.kind === "running"
              ? tc(locale, "ingest.collecting")
              : tc(locale, "ingest.collect")}
          </Button>
        </div>

        {collect.kind === "error" ? (
          <p className="flex items-center gap-2 text-sm text-destructive" role="alert" data-testid="ingest-run-error">
            <CircleAlert aria-hidden className="size-4" />
            {tc(locale, "ingest.runFailure")}
          </p>
        ) : null}

        {runView !== null ? (
          <Card data-testid="ingest-run-result" role="status">
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <CircleCheck aria-hidden className="size-4 text-emerald-600" />
                {tc(locale, "ingest.runSuccess", {
                  accepted: formatNumber(locale, runView.accepted),
                  duplicates: formatNumber(locale, runView.exact_duplicates),
                  invalid: formatNumber(locale, runView.invalid),
                  requests: formatNumber(locale, runView.requests_made),
                })}
              </CardTitle>
            </CardHeader>
            {Object.keys(runView.by_source).length > 0 ? (
              <CardContent>
                <ul className="grid gap-1 text-sm">
                  {Object.entries(runView.by_source).map(([source, value]) => (
                    <li key={source} className="flex justify-between gap-2">
                      <span>{source}</span>
                      <span className="tabular-nums">{formatNumber(locale, value)}</span>
                    </li>
                  ))}
                </ul>
              </CardContent>
            ) : null}
            {runView.failures.length > 0 ? (
              <CardContent className="grid gap-2" data-testid="ingest-failures">
                <p className="text-sm font-medium">{tc(locale, "ingest.failuresTitle")}</p>
                <p className="text-xs text-muted-foreground">
                  {tc(locale, "ingest.failuresDescription")}
                </p>
                <ul className="grid gap-1 text-sm">
                  {runView.failures.map((failure, index) => (
                    <li key={`${failure.source}-${index}`} className="flex flex-wrap gap-2">
                      <Badge variant="outline">{failure.source}</Badge>
                      <span className="text-muted-foreground">{failure.reason}</span>
                      {failure.refused ? (
                        <span className="text-xs text-muted-foreground">
                          ({tc(locale, "ingest.refused")})
                        </span>
                      ) : null}
                    </li>
                  ))}
                </ul>
              </CardContent>
            ) : null}
          </Card>
        ) : null}

        {state.kind === "loading" ? <Loading locale={locale} /> : null}
        {state.kind === "error" ? (
          <LoadError locale={locale} onRetry={() => setReloadToken((value) => value + 1)} />
        ) : null}
        {state.kind === "ready" ? (
          <>
            <p className="text-sm text-muted-foreground" data-testid="ingest-newest">
              {tc(locale, "ingest.newest")}: {when(locale, newest)}
            </p>
            {state.data.jobs.total === 0 ? (
              <Card>
                <EmptyState
                  icon={Download}
                  title={tc(locale, "ingest.emptyTitle")}
                  description={tc(locale, "ingest.emptyBody")}
                />
              </Card>
            ) : null}
            <div className="agent-stat-panels">
              <Card data-testid="ingest-by-source">
                <CardHeader>
                  <CardTitle>{tc(locale, "ingest.bySourceTitle")}</CardTitle>
                  <CardDescription>{tc(locale, "ingest.bySourceDescription")}</CardDescription>
                </CardHeader>
                <CardContent>
                  {state.data.jobs.by_source.length === 0 ? (
                    <p className="text-sm text-muted-foreground">{tc(locale, "stats.sourceEmpty")}</p>
                  ) : (
                    <Table>
                      <TableCaption className="sr-only">
                        {tc(locale, "ingest.bySourceTitle")}
                      </TableCaption>
                      <TableHeader>
                        <TableRow>
                          <TableHead scope="col">{tc(locale, "stats.source")}</TableHead>
                          <TableHead scope="col" className="text-end">
                            {tc(locale, "stats.count")}
                          </TableHead>
                          <TableHead scope="col">{tc(locale, "stats.lastCollected")}</TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {state.data.jobs.by_source.map((row) => (
                          <TableRow key={row.source}>
                            <TableCell className="font-medium"><SourceName locale={locale} source={row.source} /></TableCell>
                            <TableCell className="text-end tabular-nums">
                              <CountBar locale={locale} value={row.count} total={state.data.jobs.total} />
                            </TableCell>
                            <TableCell>{when(locale, row.last_collected_at)}</TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  )}
                </CardContent>
              </Card>
              <Card data-testid="ingest-by-day">
                <CardHeader>
                  <CardTitle>{tc(locale, "ingest.byDayTitle")}</CardTitle>
                  <CardDescription>{tc(locale, "ingest.byDayDescription")}</CardDescription>
                </CardHeader>
                <CardContent>
                  {state.data.ingest.by_day.length === 0 ? (
                    <p className="text-sm text-muted-foreground">
                      {tc(locale, "stats.activityEmpty")}
                    </p>
                  ) : (
                    <Table>
                      <TableCaption className="sr-only">{tc(locale, "ingest.byDayTitle")}</TableCaption>
                      <TableHeader>
                        <TableRow>
                          <TableHead scope="col">{tc(locale, "stats.day")}</TableHead>
                          <TableHead scope="col" className="text-end">
                            {tc(locale, "stats.newPostings")}
                          </TableHead>
                          <TableHead scope="col" className="text-end">
                            {tc(locale, "stats.seenPostings")}
                          </TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {state.data.ingest.by_day.map((row) => (
                          <TableRow key={row.day}>
                            <TableCell className="font-medium">
                              {dayLabel(locale, row.day)}
                            </TableCell>
                            <TableCell className="text-end tabular-nums">
                              {count(locale, row.first_seen)}
                            </TableCell>
                            <TableCell className="text-end tabular-nums">
                              {count(locale, row.last_seen)}
                            </TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  )}
                </CardContent>
              </Card>
            </div>
            <RunsPanel locale={locale} data={state.data} />
          </>
        ) : null}
      </div>
  );

  if (embedded) {
    return body;
  }

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, "/ingest")}
    >
      {body}
    </AppShell>
  );
}

type RescoreState =
  | { kind: "running" }
  | { kind: "done"; model: string }
  | { kind: "error"; message: LaneKey };

function rescoreError(status: number): LaneKey {
  if (status === 422) return "score.rescoreNoModel";
  if (status === 503) return "score.rescoreUnavailable";
  if (status === 502) return "score.rescoreInvalid";
  return "score.rescoreFailed";
}

export function ScorePage({
  locale,
  embedded = false,
}: {
  locale: Locale;
  embedded?: boolean;
}) {
  const account = useAccount();
  const [window, setWindow] = useState<StatsWindow>("30d");
  const [reloadToken, setReloadToken] = useState(0);
  const state = useStats(window, reloadToken);
  const [rowState, setRowState] = useState<Record<string, RescoreState>>({});

  const [gate, setGate] = useState<ProfileReadiness>("loading");
  const [retry, setRetry] = useState(0);
  const active = useRef<AbortController | null>(null);
  const rescoreBusy = Object.values(rowState).some((row) => row.kind === "running");
  const recovery = useRef<HTMLDivElement>(null);
  const pendingFocus = useRef(false);
  const rescoreTarget = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    void readProfileReadiness(controller.signal).then((value) => {
      if (!controller.signal.aborted) setGate(value);
    });
    return () => {
      controller.abort();
      active.current?.abort();
      active.current = null;
    };
  }, [retry]);

  useEffect(() => {
    if (!pendingFocus.current || gate === "loading") return;
    const region = recovery.current;
    pendingFocus.current = false;
    if (!region || (document.activeElement !== document.body && !region.contains(document.activeElement))) return;
    const target = gate === "ready"
      ? rescoreTarget.current?.isConnected ? rescoreTarget.current
        : region.closest('[data-testid="score-receipts"]')?.querySelector<HTMLElement>("[data-rescore]:not(:disabled)")
      : region.querySelector<HTMLElement>("a, button");
    target?.focus();
  }, [gate]);

  const rescore = useCallback(async (jobId: string, trigger: HTMLButtonElement) => {
    if (gate !== "ready" || active.current) return;
    const request = new AbortController();
    active.current = request;
    setRowState((previous) => ({ ...previous, [jobId]: { kind: "running" } }));
    try {
      const latest = await readProfileReadiness(request.signal);
      if (request.signal.aborted) return;
      if (latest !== "ready") {
        pendingFocus.current = document.activeElement === trigger || document.activeElement === document.body;
        rescoreTarget.current = trigger;
        setGate(latest);
        setRowState((previous) => {
          const next = { ...previous };
          delete next[jobId];
          return next;
        });
        return;
      }
      const response = await fetch(`${API_BASE}/jobs/${jobId}/score`, {
        signal: request.signal,
        method: "POST",
        cache: "no-store",
      });
      if (request.signal.aborted) return;
      if (!response.ok) {
        setRowState((previous) => ({
          ...previous,
          [jobId]: { kind: "error", message: rescoreError(response.status) },
        }));
        return;
      }
      const body: unknown = await response.json();
      if (request.signal.aborted) return;
      const model = isRecord(body) ? asString(body.model) : null;
      setRowState((previous) => ({
        ...previous,
        [jobId]: { kind: "done", model: model ?? "" },
      }));
      setReloadToken((value) => value + 1);
    } catch {
      if (request.signal.aborted) return;
      setRowState((previous) => ({
        ...previous,
        [jobId]: { kind: "error", message: "score.rescoreFailed" },
      }));
    } finally {
      if (active.current === request) active.current = null;
    }
  }, [gate]);

  const scores = state.kind === "ready" ? state.data.scores : null;

  const body = (
      <div className="agent-surface" data-testid="score-page">
        {!embedded ? <PageHeader locale={locale} title="score.title" lede="score.lede" /> : null}
        <WindowSelector locale={locale} value={window} onChange={setWindow} />

        {Object.entries(rowState).some(
          ([, row]) => row.kind === "done" || row.kind === "error",
        ) ? (
          <div className="grid gap-1" data-testid="score-rescore-status" aria-live="polite">
            {Object.entries(rowState).map(([jobId, row]) =>
              row.kind === "done" ? (
                <p key={jobId} role="status" className="text-sm text-[var(--state-success-foreground)]">
                  {tc(locale, "score.rescored", { model: row.model })}
                </p>
              ) : row.kind === "error" ? (
                <p key={jobId} role="alert" className="text-sm text-destructive">
                  {tc(locale, row.message)}
                </p>
              ) : null,
            )}
          </div>
        ) : null}

        {state.kind === "loading" ? <Loading locale={locale} /> : null}
        {state.kind === "error" ? (
          <LoadError locale={locale} onRetry={() => setReloadToken((value) => value + 1)} />
        ) : null}
        {scores !== null ? (
          <>
            {state.kind === "ready" ? <Summary locale={locale} data={state.data} /> : null}
            <Card data-testid="score-receipts">
              <CardHeader>
                <CardTitle>{tc(locale, "score.receiptsTitle")}</CardTitle>
                <CardDescription>{tc(locale, "score.receiptsDescription")}</CardDescription>
              </CardHeader>
              <CardContent className="grid gap-3">
                {scores.receipts.some((receipt) => !receipt.closed) ? (
                  <div ref={recovery} tabIndex={-1} aria-live="polite">
                    {gate === "missing" ? (
                      <Button asChild className="min-h-11">
                        <Link href={localePath(locale, "/onboarding")}>{t(locale, "home.profile.add")}</Link>
                      </Button>
                    ) : gate === "unavailable" ? (
                      <Button variant="outline" className="min-h-11" onClick={() => {
                        pendingFocus.current = true;
                        recovery.current?.focus();
                        setGate("loading");
                        setRetry((value) => value + 1);
                      }}>{t(locale, "home.profile.retry")}</Button>
                    ) : gate === "loading" ? t(locale, "home.profile.loading") : null}
                  </div>
                ) : null}
                {scores.receipts.length === 0 ? (
                  <EmptyState
                    title={tc(locale, "score.emptyTitle")}
                    description={tc(locale, "score.emptyBody")}
                  />
                ) : (
                  <Table className="agent-responsive">
                    <TableCaption className="sr-only">{tc(locale, "score.receiptsTitle")}</TableCaption>
                    <TableHeader>
                      <TableRow>
                        <TableHead scope="col">{tc(locale, "score.job")}</TableHead>
                        <TableHead scope="col">{tc(locale, "score.source")}</TableHead>
                        <TableHead scope="col" className="text-end">
                          {tc(locale, "score.score")}
                        </TableHead>
                        <TableHead scope="col">{tc(locale, "score.model")}</TableHead>
                        <TableHead scope="col" className="text-end">
                          {tc(locale, "score.tokens")}
                        </TableHead>
                        <TableHead scope="col" className="text-end">
                          {tc(locale, "score.cost")}
                        </TableHead>
                        <TableHead scope="col">{tc(locale, "score.scoredAt")}</TableHead>
                        <TableHead scope="col">
                          <span className="sr-only">{tc(locale, "score.rescore")}</span>
                        </TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {scores.receipts.map((receipt) => {
                        const row = rowState[receipt.job_id];
                        return (
                          <TableRow key={receipt.job_id}>
                            <TableCell data-label={tc(locale, "score.job")}>
                              <Link
                                className="agent-link agent-receipt-title"
                                href={localePath(locale, `/jobs?job=${encodeURIComponent(receipt.job_id)}`)}
                              >
                                <bdi>{receipt.title}</bdi>
                              </Link>
                              <span className="block text-xs text-muted-foreground">
                                {receipt.company}
                              </span>
                              {receipt.closed && (
                                <span className="block text-xs">{t(locale, "jobs.closedAtSource")}</span>
                              )}
                            </TableCell>
                            <TableCell data-label={tc(locale, "score.source")}><SourceCredit source={receipt.source} url={receipt.url} /></TableCell>
                            <TableCell data-label={tc(locale, "score.score")} className="text-end tabular-nums">
                              {scoreValue(locale, receipt.score)}
                            </TableCell>
                            <TableCell data-label={tc(locale, "score.model")}>
                              <span className="block">{receipt.model}</span>
                              <span className="block text-xs text-muted-foreground">
                                {receipt.provider}
                              </span>
                            </TableCell>
                            <TableCell data-label={tc(locale, "score.tokens")} className="text-end tabular-nums">
                              {count(locale, receipt.total_tokens)}
                            </TableCell>
                            <TableCell data-label={tc(locale, "score.cost")} className="text-end tabular-nums">
                              {cost(locale, receipt.cost_usd)}
                            </TableCell>
                            <TableCell data-label={tc(locale, "score.scoredAt")}>{when(locale, receipt.scored_at)}</TableCell>
                            <TableCell>
                              {!receipt.closed && (
                                <Button
                                  type="button"
                                  size="sm"
                                  variant="outline"
                                  className="min-h-11"
                                  onClick={(event) => void rescore(receipt.job_id, event.currentTarget)}
                                  data-rescore={receipt.job_id}
                                  disabled={gate !== "ready" || rescoreBusy}
                                >
                                  <RefreshCw aria-hidden className={row?.kind === "running" ? "animate-spin" : undefined} />
                                  {row?.kind === "running"
                                    ? tc(locale, "score.rescoring")
                                    : tc(locale, "score.rescore")}
                                </Button>
                              )}
                            </TableCell>
                          </TableRow>
                        );
                      })}
                    </TableBody>
                  </Table>
                )}
                {scores.receipts.length >= 20 ? (
                  <p className="text-xs text-muted-foreground">
                    {tc(locale, "score.truncated", { count: count(locale, scores.receipts.length) })}
                  </p>
                ) : null}
                {scores.unscored_collected > 0 ? (
                  <p className="text-xs text-muted-foreground">
                    {tc(locale, "score.unscoredNote", {
                      count: count(locale, scores.unscored_collected),
                    })}
                  </p>
                ) : null}
              </CardContent>
            </Card>
          </>
        ) : null}
      </div>
  );

  if (embedded) {
    return body;
  }

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, "/score")}
    >
      {body}
    </AppShell>
  );
}
