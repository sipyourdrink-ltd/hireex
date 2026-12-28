"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CalendarClock,
  CircleAlert,
  CircleCheck,
  Compass,
  History,
  ListTree,
  Pause,
  Play,
  RefreshCw,
  Square,
  WifiOff,
} from "lucide-react";

import laneCopy from "@/messages/lanes/discovery.json";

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
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDate, formatNumber, localePath, type Locale, type MessageValues } from "@/i18n";
import { useAccount } from "@/lib/account";
import { API_BASE } from "@/lib/api-base";
import { listRunJobs, type RunJobPage } from "@/lib/jobs-api";
import { SourceCredit } from "@/components/source-credit";

const PAGE_SIZE = 10;
const RUN_POLL_MS = 5_000;
const EVENT_RETRY_MS = 3_000;
const MIN_EVENT_POLL_MS = 250;

const WALL_MIN = 1;
const WALL_MAX = 604_800;
const NETWORK_MIN = 0;
const NETWORK_MAX = 1_000_000;
const TOKENS_MIN = 0;
const TOKENS_MAX = 100_000_000;

const RUN_STATUSES = [
  "queued",
  "active",
  "paused",
  "completed",
  "stopped_by_user",
  "limit_reached",
  "failed",
] as const;

const OPEN_STATUSES: readonly RunStatus[] = ["queued", "active", "paused"];

const MODES = ["lite", "standard"] as const;

const CADENCES = [
  { seconds: 3_600, key: "discovery.cadenceHourly" },
  { seconds: 21_600, key: "discovery.cadence6h" },
  { seconds: 43_200, key: "discovery.cadence12h" },
  { seconds: 86_400, key: "discovery.cadenceDaily" },
  { seconds: 259_200, key: "discovery.cadence3d" },
  { seconds: 604_800, key: "discovery.cadenceWeekly" },
] as const;

const EVENT_KINDS = [
  "created",
  "transitioned",
  "heartbeat",
  "usage",
  "limit_reached",
  "reclaimed",
] as const;

type RunStatus = (typeof RUN_STATUSES)[number];
type RunMode = (typeof MODES)[number];
type ControlAction = "pause" | "resume" | "stop";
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

type RunLimits = {
  max_wall_seconds: number;
  max_network_calls: number;
  max_tokens: number;
};

type RunUsage = {
  wall_seconds: number;
  network_calls: number;
  tokens: number;
};

type StopActor = "user" | "system" | "limit";

type RunView = {
  id: string;
  status: RunStatus;
  limits: RunLimits;
  usage: RunUsage;
  stop_actor: StopActor | null;
  stop_reason: string | null;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  finished_at: string | null;
  heartbeat_at: string | null;
};

type HistoryView = {
  items: RunView[];
  total: number;
  page: number;
  page_size: number;
};

type TriggerView = {
  at: string;
  run_id: string;
  status: string;
};

type ScheduleView = {
  enabled: boolean;
  interval_seconds: number;
  mode: RunMode;
  next_run_at: string | null;
  last_run_at: string | null;
  last_run_id: string | null;
  triggers: TriggerView[];
};

type EventView = {
  run_id: string;
  sequence: number;
  kind: string;
  severity: string;
  from_status: string | null;
  to_status: string | null;
  actor: string | null;
  message: string | null;
  details: Record<string, unknown>;
  created_at: string;
};

type RunEventsView = {
  run: RunView;
  events: EventView[];
  latest_sequence: number;
  poll_interval_ms: number;
};

type LogState = "idle" | "loading" | "live" | "offline";

type SectionStatus =
  | { kind: "idle" }
  | { kind: "saving" }
  | { kind: "saved" }
  | { kind: "error" };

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

function isAbort(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

function isRunStatus(value: unknown): value is RunStatus {
  return typeof value === "string" && (RUN_STATUSES as readonly string[]).includes(value);
}

function isMode(value: unknown): value is RunMode {
  return typeof value === "string" && (MODES as readonly string[]).includes(value);
}

function isStopActor(value: unknown): value is StopActor {
  return value === "user" || value === "system" || value === "limit";
}

function optionalString(value: unknown): string | null {
  return typeof value === "string" ? value : null;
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

function parseLimits(value: unknown): RunLimits | null {
  if (
    !isRecord(value) ||
    typeof value.max_wall_seconds !== "number" ||
    typeof value.max_network_calls !== "number" ||
    typeof value.max_tokens !== "number"
  ) {
    return null;
  }
  return {
    max_wall_seconds: value.max_wall_seconds,
    max_network_calls: value.max_network_calls,
    max_tokens: value.max_tokens,
  };
}

function parseUsage(value: unknown): RunUsage | null {
  if (
    !isRecord(value) ||
    typeof value.wall_seconds !== "number" ||
    typeof value.network_calls !== "number" ||
    typeof value.tokens !== "number"
  ) {
    return null;
  }
  return {
    wall_seconds: value.wall_seconds,
    network_calls: value.network_calls,
    tokens: value.tokens,
  };
}

function parseRun(value: unknown): RunView | null {
  if (!isRecord(value) || typeof value.id !== "string" || !isRunStatus(value.status)) {
    return null;
  }
  const limits = parseLimits(value.limits);
  const usage = parseUsage(value.usage);
  if (
    !limits ||
    !usage ||
    typeof value.created_at !== "string" ||
    typeof value.updated_at !== "string"
  ) {
    return null;
  }
  const actor = value.stop_actor;
  return {
    id: value.id,
    status: value.status,
    limits,
    usage,
    stop_actor: actor === null || actor === undefined ? null : isStopActor(actor) ? actor : null,
    stop_reason: optionalString(value.stop_reason),
    created_at: value.created_at,
    updated_at: value.updated_at,
    started_at: optionalString(value.started_at),
    finished_at: optionalString(value.completed_at) ?? optionalString(value.stopped_at) ?? optionalString(value.finished_at),
    heartbeat_at: optionalString(value.heartbeat_at),
  };
}

function parseHistory(value: unknown): HistoryView | null {
  if (
    !isRecord(value) ||
    !Array.isArray(value.items) ||
    typeof value.total !== "number" ||
    typeof value.page !== "number" ||
    typeof value.page_size !== "number"
  ) {
    return null;
  }
  const items: RunView[] = [];
  for (const entry of value.items) {
    const run = parseRun(entry);
    if (!run) {
      return null;
    }
    items.push(run);
  }
  return { items, total: value.total, page: value.page, page_size: value.page_size };
}

function parseTrigger(value: unknown): TriggerView | null {
  if (
    !isRecord(value) ||
    typeof value.at !== "string" ||
    typeof value.run_id !== "string" ||
    typeof value.status !== "string"
  ) {
    return null;
  }
  return { at: value.at, run_id: value.run_id, status: value.status };
}

function parseSchedule(value: unknown): ScheduleView | null {
  if (
    !isRecord(value) ||
    typeof value.enabled !== "boolean" ||
    typeof value.interval_seconds !== "number" ||
    !isMode(value.mode) ||
    !Array.isArray(value.triggers)
  ) {
    return null;
  }
  const triggers: TriggerView[] = [];
  for (const entry of value.triggers) {
    const trigger = parseTrigger(entry);
    if (!trigger) {
      return null;
    }
    triggers.push(trigger);
  }
  return {
    enabled: value.enabled,
    interval_seconds: value.interval_seconds,
    mode: value.mode,
    next_run_at: optionalString(value.next_run_at),
    last_run_at: optionalString(value.last_run_at),
    last_run_id: optionalString(value.last_run_id),
    triggers,
  };
}

function parseEvent(value: unknown): EventView | null {
  if (
    !isRecord(value) ||
    typeof value.run_id !== "string" ||
    typeof value.sequence !== "number" ||
    typeof value.kind !== "string" ||
    typeof value.severity !== "string" ||
    typeof value.created_at !== "string"
  ) {
    return null;
  }
  return {
    run_id: value.run_id,
    sequence: value.sequence,
    kind: value.kind,
    severity: value.severity,
    from_status: optionalString(value.from_status),
    to_status: optionalString(value.to_status),
    actor: optionalString(value.actor),
    message: optionalString(value.message),
    details: isRecord(value.details) ? value.details : {},
    created_at: value.created_at,
  };
}

function parseEvents(value: unknown): RunEventsView | null {
  const run = isRecord(value) ? parseRun(value.run) : null;
  if (
    !isRecord(value) ||
    !run ||
    !Array.isArray(value.events) ||
    typeof value.latest_sequence !== "number" ||
    typeof value.poll_interval_ms !== "number"
  ) {
    return null;
  }
  const events: EventView[] = [];
  for (const entry of value.events) {
    const event = parseEvent(entry);
    if (!event || event.run_id !== run.id) {
      return null;
    }
    events.push(event);
  }
  return {
    run,
    events,
    latest_sequence: value.latest_sequence,
    poll_interval_ms: value.poll_interval_ms,
  };
}

function isTerminal(status: RunStatus): boolean {
  return status !== "queued" && status !== "active" && status !== "paused";
}

function pickCurrent(items: RunView[]): RunView | null {
  return items.find((run) => OPEN_STATUSES.includes(run.status)) ?? items[0] ?? null;
}

function shortId(id: string): string {
  return id.slice(0, 8);
}

function statusLabel(locale: Locale, status: RunStatus): string {
  return tc(locale, `discovery.status.${status}` as LaneKey);
}

function statusVariant(
  status: RunStatus,
): "default" | "secondary" | "outline" | "destructive" {
  if (status === "active") {
    return "default";
  }
  if (status === "limit_reached" || status === "failed") {
    return "destructive";
  }
  if (status === "queued" || status === "completed") {
    return "secondary";
  }
  return "outline";
}

function eventDetail(locale: Locale, event: EventView): string | null {
  const failures = (Array.isArray(event.details.failures) ? event.details.failures : [])
    .flatMap((failure: unknown) => {
      if (!isRecord(failure) || typeof failure.source !== "string" || typeof failure.reason !== "string") return [];
      return [tc(locale, failure.refused === true ? "discovery.sourceRefused" : "discovery.sourceFailed", {
        source: `\u2068${failure.source}\u2069`, reason: `\u2068${failure.reason}\u2069`,
      })];
    });
  if (failures.length > 0) return [event.message, ...failures].filter(Boolean).join("\n");
  if (event.message) {
    return event.message;
  }
  if (event.from_status && event.to_status && isRunStatus(event.from_status) && isRunStatus(event.to_status)) {
    return tc(locale, "discovery.eventTransition", {
      from: statusLabel(locale, event.from_status),
      to: statusLabel(locale, event.to_status),
    });
  }
  const parts = Object.entries(event.details)
    .map(([key, value]) => {
      if (value === null || value === undefined) {
        return null;
      }
      const rendered = typeof value === "object" ? JSON.stringify(value) : String(value);
      return `${key}: ${rendered}`;
    })
    .filter((entry): entry is string => entry !== null);
  return parts.length > 0 ? parts.join(" · ") : null;
}

function eventKindLabel(locale: Locale, kind: string): string {
  if ((EVENT_KINDS as readonly string[]).includes(kind)) {
    return tc(locale, `discovery.eventKinds.${kind}` as LaneKey);
  }
  return kind;
}

function dateLabel(locale: Locale, iso: string): string {
  return formatDate(locale, new Date(iso), { dateStyle: "medium", timeStyle: "short" });
}

function parseLimit(value: string, min: number, max: number): number | null {
  const trimmed = value.trim();
  if (!/^\d+$/.test(trimmed)) {
    return null;
  }
  const number = Number(trimmed);
  if (!Number.isSafeInteger(number) || number < min || number > max) {
    return null;
  }
  return number;
}

function mergeRun(items: RunView[], run: RunView): RunView[] {
  const index = items.findIndex((entry) => entry.id === run.id);
  if (index === -1) {
    return items;
  }
  const next = items.slice();
  next[index] = run;
  return next;
}

const RING_DURATION_MS = 180;

function easeOutCubic(t: number): number {
  return 1 - (1 - t) ** 3;
}

function paintRing(el: HTMLElement | null, token: string, percent: number) {
  if (!el) {
    return;
  }
  const deg = Math.max(0, Math.min(100, percent)) * 3.6;
  el.style.background = `conic-gradient(var(${token}) 0 ${deg}deg, var(--border) ${deg}deg 360deg)`;
}

/**
 * MeterRing — a conic-gradient usage donut with a single accent colour per
 * meter (sage for time, terracotta for network, mustard for tokens),
 * mirroring the tier-ring pattern from the design system. The arc fills from
 * zero on mount; the centre keeps the rounded percentage and the finite
 * "used of limit" text stays under it for screen readers and assertions.
 */
function MeterRing({
  locale,
  label,
  used,
  limit,
  token,
  ariaLabel,
}: {
  locale: Locale;
  label: string;
  used: number;
  limit: number;
  token: string;
  ariaLabel: string;
}) {
  const ratio = limit > 0 ? used / limit : used > 0 ? 1 : 0;
  const percent = Math.max(0, Math.min(100, ratio * 100));
  const ringRef = useRef<HTMLDivElement>(null);
  const paintedRef = useRef(0);

  useEffect(() => {
    const element = ringRef.current;
    if (!element) {
      return;
    }
    const from = paintedRef.current;
    paintedRef.current = percent;
    const reduced =
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduced || typeof requestAnimationFrame !== "function") {
      paintRing(element, token, percent);
      return;
    }
    let frame = 0;
    const startedAt = performance.now();
    paintRing(element, token, from);
    const tick = (now: number) => {
      const progress = Math.min(1, (now - startedAt) / RING_DURATION_MS);
      paintRing(element, token, from + (percent - from) * easeOutCubic(progress));
      if (progress < 1) {
        frame = requestAnimationFrame(tick);
      }
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [percent, token]);

  return (
    <div className="grid justify-items-center gap-2 rounded-lg border border-border/70 bg-background/40 px-3 py-4">
      <span className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
        {label}
      </span>
      <div
        ref={ringRef}
        role="img"
        aria-label={ariaLabel}
        className="relative grid place-items-center rounded-full"
        style={{
          width: "min(100%, 6rem)",
          aspectRatio: "1",
          background: `conic-gradient(var(${token}) 0 ${percent * 3.6}deg, var(--border) ${percent * 3.6}deg 360deg)`,
        }}
      >
        <div
          className="grid place-items-center rounded-full bg-card shadow-[inset_0_0_0_1px_var(--border)]"
          style={{ width: "81.25%", aspectRatio: "1" }}
        >
          <span className="text-lg font-semibold tabular-nums text-foreground">
            {Math.round(percent)}%
          </span>
        </div>
      </div>
      <span className="text-xs tabular-nums text-muted-foreground">
        {tc(locale, "discovery.usageValue", {
          used: formatNumber(locale, Math.round(used)),
          limit: formatNumber(locale, limit),
        })}
      </span>
    </div>
  );
}

type LifecycleSegment = {
  key: string;
  label: string;
  color: string;
  pct: number;
};

const TERMINAL_TONE: Partial<Record<RunStatus, string>> = {
  active: "var(--chart-2)",
  paused: "var(--chart-3)",
  completed: "var(--chart-2)",
  stopped_by_user: "var(--chart-5)",
  limit_reached: "var(--destructive)",
  failed: "var(--destructive)",
};

function lifecycleSegments(run: RunView, locale: Locale): {
  segments: LifecycleSegment[];
  from: string;
  to: string;
} {
  const created = Date.parse(run.created_at);
  const started = run.started_at ? Date.parse(run.started_at) : null;
  const finished = run.finished_at ? Date.parse(run.finished_at) : null;
  const heartbeat = run.heartbeat_at ? Date.parse(run.heartbeat_at) : null;
  const now = Date.now();
  const end = finished ?? Math.max(now, started ?? created, heartbeat ?? 0);
  const total = Math.max(end - created, 1);
  const tone = TERMINAL_TONE[run.status] ?? "var(--chart-5)";
  const segments: LifecycleSegment[] = [];

  const queueEnd = started ?? end;
  if (queueEnd > created) {
    segments.push({
      key: "queued",
      label: tc(locale, "discovery.lifecycleQueued"),
      color: "var(--chart-3)",
      pct: ((queueEnd - created) / total) * 100,
    });
  }

  if (started && started < end) {
    const pausedAt = run.status === "paused" ? Math.min(heartbeat ?? end, end) : end;
    if (pausedAt > started) {
      segments.push({
        key: run.status === "paused" ? "active" : "run",
        label:
          run.status === "paused"
            ? tc(locale, "discovery.lifecycleRunning")
            : tc(locale, "discovery.lifecycleFinished"),
        color: run.status === "paused" ? "var(--chart-2)" : tone,
        pct: ((pausedAt - started) / total) * 100,
      });
    }
    if (run.status === "paused" && end > pausedAt) {
      segments.push({
        key: "paused",
        label: tc(locale, "discovery.lifecyclePaused"),
        color: "var(--chart-3)",
        pct: ((end - pausedAt) / total) * 100,
      });
    }
  }

  // A queued-only run still needs a visible strip.
  if (segments.length === 0) {
    segments.push({
      key: "queued",
      label: tc(locale, "discovery.lifecycleQueued"),
      color: "var(--chart-3)",
      pct: 100,
    });
  }

  // Every non-zero phase keeps a sliver so transitions stay legible.
  const floor = 4;
  const raised = segments.map((segment) => ({
    ...segment,
    pct: segment.pct > 0 ? Math.max(floor, segment.pct) : floor,
  }));
  const sum = raised.reduce((acc, segment) => acc + segment.pct, 0);
  const normalized = raised.map((segment) => ({
    ...segment,
    pct: (segment.pct / sum) * 100,
  }));

  return {
    segments: normalized,
    from: formatDate(locale, new Date(created), { dateStyle: "medium", timeStyle: "short" }),
    to: formatDate(locale, new Date(end), { dateStyle: "medium", timeStyle: "short" }),
  };
}

/**
 * RunTimeline — a Gantt-like strip of the run's lifecycle: queued, then the
 * running phase coloured by its live/terminal status, plus a paused sliver
 * when the run is parked. Widths are real time spans, with a minimum sliver
 * so short phases remain visible.
 */
function RunTimeline({ run, locale }: { run: RunView; locale: Locale }) {
  const { segments, from, to } = useMemo(() => lifecycleSegments(run, locale), [run, locale]);
  const statusText = statusLabel(locale, run.status);
  return (
    <div className="grid gap-2 rounded-lg border border-border/70 bg-background/40 px-4 py-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
          {tc(locale, "discovery.lifecycleTitle")}
        </span>
        <div className="flex flex-wrap items-center gap-1.5" aria-hidden>
          {segments.map((segment) => (
            <span
              key={segment.key}
              title={segment.label}
              className="size-2 rounded-full"
              style={{ backgroundColor: segment.color }}
            />
          ))}
        </div>
      </div>
      <div
        role="img"
        aria-label={tc(locale, "discovery.lifecycleAria", { from, to, status: statusText })}
        className="flex h-3 w-full gap-0.5 overflow-hidden rounded-full bg-muted"
      >
        {segments.map((segment) => (
          <span
            key={segment.key}
            title={`${segment.label} · ${Math.round(segment.pct)}%`}
            style={{ width: `${segment.pct}%`, backgroundColor: segment.color }}
          />
        ))}
      </div>
      <div className="flex justify-between text-[11px] tabular-nums text-muted-foreground">
        <time dateTime={run.created_at}>{from}</time>
        <time dateTime={run.finished_at ?? run.updated_at}>{to}</time>
      </div>
    </div>
  );
}

/*
 * Event kinds get their own hue so the log can be skimmed by colour:
 * created = blue, transitioned = green, usage = amber, limit_reached = red,
 * reclaimed = grey. Heartbeats stay quiet.
 */
const EVENT_DOT: Record<string, string> = {
  created: "bg-sky-500",
  transitioned: "bg-emerald-500",
  usage: "bg-amber-500",
  limit_reached: "bg-red-500",
  reclaimed: "bg-zinc-400",
  heartbeat: "bg-border",
};


function SelectedRunJobs({ runId, locale, revision }: { runId: string; locale: Locale; revision: string }) {
  const [page, setPage] = useState(1);
  const [retry, setRetry] = useState(0);
  const [data, setData] = useState<RunJobPage | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function read() {
      try {
        const next = await listRunJobs(runId, page, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setData(next);
        setFailed(false);
        if (next.run.status === "queued" || next.run.status === "active") {
          timer = setTimeout(read, RUN_POLL_MS);
        }
      } catch {
        if (!controller.signal.aborted) setFailed(true);
      }
    }
    void read();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [runId, page, retry, revision]);

  const visible = data?.page === page ? data : null;
  return (
    <section className="grid gap-2" aria-label={tc(locale, "discovery.resultsTitle")}>
      <h3 className="font-semibold">{tc(locale, "discovery.resultsTitle")}</h3>
      {failed ? (
        <Button variant="outline" onClick={() => setRetry((value) => value + 1)}>
          {tc(locale, "discovery.resultsRetry")}
        </Button>
      ) : visible ? (
        <>
          <p role="status">{tc(locale, `discovery.results.${visible.run.state}`)}</p>
          {visible.total === 0 && visible.run.observed_count > 0 && (
            <p>{tc(locale, "discovery.resultsFiltered")}</p>
          )}
          <ul className="grid gap-2">
            {visible.items.map((job) => (
              <li key={job.id}>
                <Link className="underline" href={localePath(locale, `/jobs?job=${encodeURIComponent(job.id)}`)}>
                  <bdi>{job.title} · {job.company}</bdi>
                </Link>
                <> · <SourceCredit source={job.source} url={job.url} /></>
                {job.score !== null && (
                  <span> · {tc(locale, job.score_origin === "reused" ? "discovery.reusedScore" : "discovery.savedScore",
                    { score: formatNumber(locale, job.score) })}</span>
                )}
              </li>
            ))}
          </ul>
          {(page > 1 || visible.has_next) && (
            <div className="flex gap-2">
              <Button variant="outline" disabled={page === 1} onClick={() => setPage(page - 1)}>{tc(locale, "discovery.previous")}</Button>
              <Button variant="outline" disabled={!visible.has_next} onClick={() => setPage(page + 1)}>{tc(locale, "discovery.next")}</Button>
            </div>
          )}
        </>
      ) : <Skeleton className="h-5 w-32" />}
      <Link className="underline" href={localePath(locale, "/jobs?view=saved")}>{tc(locale, "discovery.savedJobs")}</Link>
    </section>
  );
}

export default function DiscoveryPage({
  locale,
  embedded = false,
}: {
  locale: Locale;
  embedded?: boolean;
}) {
  const account = useAccount();

  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [reloadToken, setReloadToken] = useState(0);

  const [currentRun, setCurrentRun] = useState<RunView | null>(null);
  const [history, setHistory] = useState<HistoryView | null>(null);
  const [historyState, setHistoryState] = useState<"loading" | "ready" | "error">("loading");
  const [filter, setFilter] = useState<RunStatus | "all">("all");
  const [page, setPage] = useState(1);
  const [settledHistoryKey, setSettledHistoryKey] = useState("");

  const [schedule, setSchedule] = useState<ScheduleView | null>(null);
  const [scheduleEnabled, setScheduleEnabled] = useState(false);
  const [scheduleMode, setScheduleMode] = useState<RunMode>("lite");
  const [cadence, setCadence] = useState("86400");
  const [scheduleStatus, setScheduleStatus] = useState<SectionStatus>({ kind: "idle" });

  const [mode, setMode] = useState<RunMode>("lite");
  const [wallLimit, setWallLimit] = useState("3600");
  const [networkLimit, setNetworkLimit] = useState("500");
  const [tokenLimit, setTokenLimit] = useState("200000");
  const [startState, setStartState] = useState<"idle" | "starting" | "invalid" | "failed">("idle");

  const [busy, setBusy] = useState<ControlAction | null>(null);
  const [controlError, setControlError] = useState<"failed" | "stale" | "missing" | null>(null);
  const [stopOpen, setStopOpen] = useState(false);
  const [stopReason, setStopReason] = useState("");
  const stopButton = useRef<HTMLButtonElement>(null);
  const currentSummary = useRef<HTMLDivElement>(null);

  const [logRunId, setLogRunId] = useState<string | null>(null);
  const [logRun, setLogRun] = useState<RunView | null>(null);
  function selectLogRun(id: string) {
    const url = new URL(window.location.href);
    url.searchParams.set("run_id", id);
    window.history.replaceState(window.history.state, "", url);
    setLogRunId(id);
  }
  const [events, setEvents] = useState<EventView[]>([]);
  const [logState, setLogState] = useState<LogState>("idle");
  const [eventRunId, setEventRunId] = useState<string | null>(null);

  const [executeFailedId, setExecuteFailedId] = useState<string | null>(null);
  const [executionPendingId, setExecutionPendingId] = useState<string | null>(null);
  const executionPending = useRef<{ id: string; version: number } | null>(null);
  const recoveryRead = useRef<AbortController | null>(null);
  const [retrying, setRetrying] = useState(false);
  const currentRunRef = useRef<RunView | null>(null);
  const commandVersion = useRef(0);
  const runRevision = useRef(0);
  const commandBusy = useRef(false);
  const commandRequests = useRef(new Set<AbortController>());

  const applyRun = useCallback((run: RunView) => {
    currentRunRef.current = run;
    runRevision.current += 1;
    setCurrentRun(run);
    setHistory((previous) =>
      previous ? { ...previous, items: mergeRun(previous.items, run) } : previous,
    );
    setExecuteFailedId((previous) =>
      previous && (previous !== run.id || isTerminal(run.status)) ? null : previous,
    );
  }, []);

  const newCommandRequest = () => {
    const request = new AbortController();
    commandRequests.current.add(request);
    return request;
  };

  useEffect(() => () => {
    commandVersion.current += 1;
    for (const request of commandRequests.current) request.abort();
    commandRequests.current.clear();
  }, []);

  // Reset the event stream when the selected run changes (render-time
  // state adjustment; the subscription effect only fetches).
  if (logRunId !== eventRunId) {
    setEventRunId(logRunId);
    setEvents([]);
    setLogRun((previous) => (previous?.id === logRunId ? previous : null));
    setLogState(logRunId === null ? "idle" : "loading");
  }

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();

    Promise.all([
      fetchJson(`/discovery/runs?page=1&page_size=5`, { signal: controller.signal }),
      fetchJson(`/discovery/schedule`, { signal: controller.signal }),
    ])
      .then(([historyBody, scheduleBody]) => {
        if (cancelled) {
          return;
        }
        const nextHistory = parseHistory(historyBody);
        const nextSchedule = parseSchedule(scheduleBody);
        if (!nextHistory || !nextSchedule) {
          setLoadError(true);
          setLoading(false);
          return;
        }
        setHistory(nextHistory);
        setHistoryState("ready");
        setSettledHistoryKey("all:1:0");
        if (!currentRunRef.current) {
          const next = pickCurrent(nextHistory.items);
          if (next) applyRun(next);
        }
        const linked = new URLSearchParams(window.location.search).get("run_id");
        const linkedRun = linked && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(linked)
          ? linked : null;
        setLogRunId((previous) => previous ?? linkedRun ?? pickCurrent(nextHistory.items)?.id ?? null);
        setSchedule(nextSchedule);
        setScheduleEnabled(nextSchedule.enabled);
        setScheduleMode(nextSchedule.mode);
        setCadence(String(nextSchedule.interval_seconds));
        setLoadError(false);
        setLoading(false);
      })
      .catch((error: unknown) => {
        if (cancelled || isAbort(error)) {
          return;
        }
        setLoadError(true);
        setLoading(false);
      });

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [applyRun, reloadToken]);

  useEffect(() => {
    if (loading) {
      return;
    }
    let cancelled = false;
    const controller = new AbortController();
    const query = new URLSearchParams({ page: String(page), page_size: String(PAGE_SIZE) });
    if (filter !== "all") {
      query.set("status", filter);
    }
    const key = `${filter}:${page}:${reloadToken}`;
    fetchJson(`/discovery/runs?${query.toString()}`, { signal: controller.signal })
      .then((body) => {
        if (cancelled) {
          return;
        }
        const next = parseHistory(body);
        if (!next) {
          setHistoryState("error");
          setSettledHistoryKey(key);
          return;
        }
        setHistory(next);
        setHistoryState("ready");
        setSettledHistoryKey(key);
      })
      .catch((error: unknown) => {
        if (cancelled || isAbort(error)) {
          return;
        }
        setHistoryState("error");
        setSettledHistoryKey(key);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [filter, page, loading, reloadToken]);

  useEffect(() => {
    if (!currentRun || isTerminal(currentRun.status)) {
      return;
    }
    const id = currentRun.id;
    let cancelled = false;
    const timer = setInterval(() => {
      const version = commandVersion.current;
      const revision = runRevision.current;
      fetchJson(`/discovery/runs/${id}`)
        .then(parseRun)
        .then((run) => {
          if (
            cancelled || !run || run.id !== id || commandBusy.current ||
            version !== commandVersion.current || revision !== runRevision.current
          ) {
            return;
          }
          if (currentRunRef.current?.id !== id) return;
          applyRun(run);
          setSettledHistoryKey("all:1:0");
          setLogRun((previous) => (previous?.id === id ? run : previous));
        })
        .catch(() => undefined);
    }, RUN_POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [applyRun, currentRun]);

  useEffect(() => {
    if (!logRunId) {
      return;
    }
    let cancelled = false;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let cursor = 0;


    const tick = async () => {
      try {
        const body = await fetchJson(
          `/discovery/runs/${logRunId}/events?after=${cursor}`,
          { signal: controller.signal },
        );
        const view = parseEvents(body);
        if (!view || view.run.id !== logRunId) {
          throw new Error("malformed events response");
        }
        if (cancelled) {
          return;
        }
        cursor = view.latest_sequence;
        if (view.events.length > 0) {
          setEvents((previous) => [...previous, ...view.events]);
        }
        setLogRun((previous) =>
          previous?.id === view.run.id && Date.parse(previous.updated_at) > Date.parse(view.run.updated_at)
            ? previous : view.run,
        );
        setLogState("live");
        const terminal = isTerminal(view.run.status);
        // A terminal run can still have more event pages after this cursor.
        if (terminal && view.events.length === 0) {
          return;
        }
        const delay = terminal ? 0 : Math.max(MIN_EVENT_POLL_MS, view.poll_interval_ms);
        timer = setTimeout(tick, delay);
      } catch (error) {
        if (cancelled || isAbort(error)) {
          return;
        }
        setLogState("offline");
        timer = setTimeout(tick, EVENT_RETRY_MS);
      }
    };

    tick();

    return () => {
      cancelled = true;
      clearTimeout(timer);
      controller.abort();
    };
  }, [logRunId, reloadToken]);

  const retry = useCallback(() => {
    setLoadError(false);
    setLoading(true);
    setReloadToken((value) => value + 1);
  }, []);

  async function executeRun(id: string, version: number) {
    if (executionPending.current?.id === id) return;
    executionPending.current = { id, version };
    setExecutionPendingId(id);
    const request = newCommandRequest();
    try {
      const body = await fetchJson("/discovery/runs/" + id + "/execute", {
        method: "POST",
        signal: request.signal,
      });
      const run = parseRun(isRecord(body) ? body.run : null);
      if (!run || run.id !== id) throw new Error("malformed execution response");
      const current = currentRunRef.current;
      if (
        request.signal.aborted || commandVersion.current !== version ||
        current?.id !== id || !["queued", "active"].includes(current.status)
      ) return;
      applyRun(run);
      setLogRun((previous) => previous?.id === id ? run : previous);
      setExecuteFailedId(null);
      setControlError(null);
      setReloadToken((value) => value + 1);
    } catch (error) {
      if (
        !request.signal.aborted && !isAbort(error) &&
        commandVersion.current === version && currentRunRef.current?.id === id &&
        ["queued", "active"].includes(currentRunRef.current.status)
      ) {
        setExecuteFailedId(id);
      }
    } finally {
      commandRequests.current.delete(request);
      if (executionPending.current?.version === version) {
        executionPending.current = null;
        setExecutionPendingId(null);
      }
    }
  }

  async function retryExecution() {
    const id = executeFailedId ?? (currentRunRef.current?.status === "queued" ? currentRunRef.current.id : null);
    if (!id || commandBusy.current || executionPending.current?.id === id) return;
    const version = ++commandVersion.current;
    commandBusy.current = true;
    setRetrying(true);
    const request = newCommandRequest();
    recoveryRead.current = request;
    try {
      const body = await fetchJson("/discovery/runs/" + id, { signal: request.signal });
      const run = parseRun(body);
      if (!run || run.id !== id) throw new Error("malformed run response");
      if (request.signal.aborted || commandVersion.current !== version) return;
      applyRun(run);
      selectLogRun(run.id);
      setLogRun(run);
      setControlError(null);
      setExecuteFailedId(null);
      if (run.status === "queued") void executeRun(id, version);
    } catch {
      // Keep the run-specific unconfirmed state until a later authoritative
      // read succeeds. A failed status read does not prove control failure.
      if (!request.signal.aborted && commandVersion.current === version && currentRunRef.current?.id === id) {
        setExecuteFailedId(id);
      }
    } finally {
      if (commandVersion.current === version) {
        commandBusy.current = false;
        setRetrying(false);
      }
      if (recoveryRead.current === request) recoveryRead.current = null;
      commandRequests.current.delete(request);
    }
  }

  async function startRun(
    runMode: RunMode = mode,
    limitsOverride?: { wall: string; network: string; tokens: string },
  ) {
    const wallSource = limitsOverride?.wall ?? wallLimit;
    const networkSource = limitsOverride?.network ?? networkLimit;
    const tokenSource = limitsOverride?.tokens ?? tokenLimit;
    const wall = parseLimit(wallSource, WALL_MIN, WALL_MAX);
    const network = parseLimit(networkSource, NETWORK_MIN, NETWORK_MAX);
    const tokens = parseLimit(tokenSource, TOKENS_MIN, TOKENS_MAX);
    if (wall === null || network === null || tokens === null) {
      setStartState("invalid");
      return;
    }
    if (commandBusy.current || (currentRunRef.current && !isTerminal(currentRunRef.current.status))) return;
    commandBusy.current = true;
    const version = ++commandVersion.current;
    const request = newCommandRequest();
    setExecuteFailedId(null);
    setStartState("starting");
    try {
      const body = await fetchJson(`/discovery/runs`, {
        method: "POST",
        signal: request.signal,
        body: JSON.stringify({
          mode: runMode,
          limits: {
            max_wall_seconds: wall,
            max_network_calls: network,
            max_tokens: tokens,
          },
        }),
      });
      const run = parseRun(body);
      if (!run) {
        throw new Error("malformed run response");
      }
      if (request.signal.aborted || commandVersion.current !== version) return;
      applyRun(run);
      selectLogRun(run.id);
      setLogRun(run);
      setStartState("idle");
      setControlError(null);
      setReloadToken((value) => value + 1);
      if (run.status === "queued") void executeRun(run.id, version);
    } catch (error) {
      if (!request.signal.aborted && !isAbort(error)) setStartState("failed");
    } finally {
      commandBusy.current = false;
      commandRequests.current.delete(request);
    }
  }

  const startWithDefaults = () => {
    setMode("lite");
    setWallLimit("3600");
    setNetworkLimit("500");
    setTokenLimit("200000");
    void startRun("lite", { wall: "3600", network: "500", tokens: "200000" });
  };

  const control = async (action: ControlAction) => {
    if (!currentRun || (commandBusy.current && !(action === "stop" && recoveryRead.current)) ||
      (action === "resume" && executionPending.current?.id === currentRun.id)) {
      return;
    }
    if (action === "stop" && recoveryRead.current) {
      recoveryRead.current.abort();
      recoveryRead.current = null;
      setRetrying(false);
    }
    const id = currentRun.id;
    const version = ++commandVersion.current;
    const request = newCommandRequest();
    commandBusy.current = true;
    setExecuteFailedId(null);
    setBusy(action);
    setControlError(null);
    try {
      const reason = action === "stop" ? stopReason.trim() : "";
      const body =
        action === "stop" ? JSON.stringify({ reason: reason.length > 0 ? reason : null }) : undefined;
      const response = await fetchJson(`/discovery/runs/${currentRun.id}/${action}`, {
        method: "POST",
        body,
        signal: request.signal,
      });
      const run = parseRun(response);
      if (!run || run.id !== id) {
        throw new Error("malformed run response");
      }
      if (request.signal.aborted || commandVersion.current !== version) return;
      applyRun(run);
      setLogRun((previous) => (previous?.id === run.id ? run : previous));
      if (action === "resume" && ["queued", "active"].includes(run.status)) {
        void executeRun(id, version);
      }
      if (action === "stop") {
        setStopOpen(false);
        setStopReason("");
      }
    } catch (error) {
      if (request.signal.aborted || isAbort(error)) return;
      const status = error instanceof ApiError ? error.status : 0;
      if (status === 409) {
        setControlError("stale");
        setReloadToken((value) => value + 1);
      } else if (status === 404) {
        setControlError("missing");
        setReloadToken((value) => value + 1);
      } else {
        setControlError("failed");
      }
    } finally {
      commandRequests.current.delete(request);
      if (commandVersion.current === version) {
        commandBusy.current = false;
        setBusy(null);
      }
    }
  };

  const saveSchedule = async () => {
    const interval = Number(cadence);
    if (!Number.isSafeInteger(interval) || interval < 60 || interval > 2_592_000) {
      setScheduleStatus({ kind: "error" });
      return;
    }
    setScheduleStatus({ kind: "saving" });
    try {
      const body = await fetchJson(`/discovery/schedule`, {
        method: "PUT",
        body: JSON.stringify({
          enabled: scheduleEnabled,
          interval_seconds: interval,
          mode: scheduleMode,
        }),
      });
      const next = parseSchedule(body);
      if (!next) {
        throw new Error("malformed schedule response");
      }
      setSchedule(next);
      setScheduleEnabled(next.enabled);
      setScheduleMode(next.mode);
      setCadence(String(next.interval_seconds));
      setScheduleStatus({ kind: "saved" });
    } catch {
      setScheduleStatus({ kind: "error" });
    }
  };

  const pages = history ? Math.max(1, Math.ceil(history.total / Math.max(1, history.page_size))) : 1;

  const scheduleDirty = useMemo(() => {
    if (!schedule) {
      return false;
    }
    return (
      scheduleEnabled !== schedule.enabled ||
      scheduleMode !== schedule.mode ||
      Number(cadence) !== schedule.interval_seconds
    );
  }, [cadence, schedule, scheduleEnabled, scheduleMode]);

  const usageRows = currentRun
    ? [
        {
          key: "time",
          label: tc(locale, "discovery.usageTime"),
          used: currentRun.usage.wall_seconds,
          limit: currentRun.limits.max_wall_seconds,
          token: "--chart-2",
        },
        {
          key: "network",
          label: tc(locale, "discovery.usageNetwork"),
          used: currentRun.usage.network_calls,
          limit: currentRun.limits.max_network_calls,
          token: "--chart-1",
        },
        {
          key: "tokens",
          label: tc(locale, "discovery.usageTokens"),
          used: currentRun.usage.tokens,
          limit: currentRun.limits.max_tokens,
          token: "--chart-3",
        },
      ]
    : [];

  const exhausted = usageRows.filter((row) => row.used >= row.limit && row.limit > 0);

  const controlErrorText =
    controlError === "stale"
      ? tc(locale, "discovery.controlStale")
      : controlError === "missing"
        ? tc(locale, "discovery.controlMissing")
        : controlError === "failed"
          ? tc(locale, "discovery.controlFailed")
          : null;

  const logTitle = logRunId
    ? tc(locale, "discovery.logSelected", { id: shortId(logRunId) })
    : tc(locale, "discovery.logsTitle");

  const body = (
    <>
      <div className="agent-surface" data-testid="discovery-page">
        {!embedded ? (
          <header className="grid gap-2">
            <h1 className="text-2xl font-semibold tracking-tight">{tc(locale, "discovery.title")}</h1>
            <p className="max-w-prose text-sm text-muted-foreground">{tc(locale, "discovery.lede")}</p>
          </header>
        ) : null}

        {loading ? (
          <div className="grid gap-3" role="status" aria-busy="true" aria-live="polite">
            <span className="sr-only">{tc(locale, "discovery.loading")}</span>
            <Skeleton className="h-10 w-full max-w-xl" />
            <Skeleton className="h-48 w-full" />
          </div>
        ) : null}

        {!loading && loadError ? (
          <Card role="alert" data-testid="discovery-error">
            <CardHeader>
              <CardTitle>{tc(locale, "discovery.loadErrorTitle")}</CardTitle>
              <CardDescription>{tc(locale, "discovery.loadErrorBody")}</CardDescription>
            </CardHeader>
            <CardFooter>
              <Button onClick={retry} className="min-h-11">
                <RefreshCw aria-hidden />
                {tc(locale, "discovery.retry")}
              </Button>
            </CardFooter>
          </Card>
        ) : null}

        {!loading && !loadError ? (
          <div className="grid gap-6">
            <nav className="agent-jumps" aria-label={tc(locale, "discovery.title")}>
              <Button asChild variant="ghost">
                <a href="#discovery-start"><Play aria-hidden />{tc(locale, "discovery.jumpStart")}</a>
              </Button>
              <Button asChild variant="ghost">
                <a href="#discovery-history"><History aria-hidden />{tc(locale, "discovery.jumpHistory")}</a>
              </Button>
              <Button asChild variant="ghost">
                <a href="#discovery-logs"><ListTree aria-hidden />{tc(locale, "discovery.jumpLogs")}</a>
              </Button>
              <Button asChild variant="ghost">
                <a href="#discovery-schedule"><CalendarClock aria-hidden />{tc(locale, "discovery.jumpSchedule")}</a>
              </Button>
            </nav>
            <Card data-testid="discovery-current" ref={currentSummary} tabIndex={-1}>
              <CardHeader>
                <CardTitle>
                  <h2 className="text-base font-semibold">{tc(locale, "discovery.currentTitle")}</h2>
                </CardTitle>
                <CardDescription>{tc(locale, "discovery.currentDescription")}</CardDescription>
              </CardHeader>
              <CardContent>
                {currentRun ? (
                  <div className="grid gap-5">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant={statusVariant(currentRun.status)}>
                        {statusLabel(locale, currentRun.status)}
                      </Badge>
                      <span className="font-mono text-xs text-muted-foreground">
                        {shortId(currentRun.id)}
                      </span>
                    </div>

                    <RunTimeline run={currentRun} locale={locale} />

                    <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2 lg:grid-cols-3">
                      <div className="grid gap-0.5">
                        <dt className="text-xs text-muted-foreground">{tc(locale, "discovery.createdAt")}</dt>
                        <dd>{dateLabel(locale, currentRun.created_at)}</dd>
                      </div>
                      <div className="grid gap-0.5">
                        <dt className="text-xs text-muted-foreground">{tc(locale, "discovery.startedAt")}</dt>
                        <dd>{currentRun.started_at ? dateLabel(locale, currentRun.started_at) : tc(locale, "discovery.never")}</dd>
                      </div>
                      <div className="grid gap-0.5">
                        <dt className="text-xs text-muted-foreground">{tc(locale, "discovery.finishedAt")}</dt>
                        <dd>{currentRun.finished_at ? dateLabel(locale, currentRun.finished_at) : tc(locale, "discovery.never")}</dd>
                      </div>
                    </dl>

                    <div className="grid gap-3">
                      <h3 className="text-sm font-medium">{tc(locale, "discovery.usageTitle")}</h3>
                      <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,8.5rem),1fr))] gap-3">
                        {usageRows.map((row) => (
                          <MeterRing
                            key={row.key}
                            locale={locale}
                            label={row.label}
                            used={row.used}
                            limit={row.limit}
                            token={row.token}
                            ariaLabel={tc(locale, "discovery.usageAria", {
                              label: row.label,
                              percent: Math.round(row.limit > 0 ? Math.min(100, (row.used / row.limit) * 100) : 0),
                              used: formatNumber(locale, Math.round(row.used)),
                              limit: formatNumber(locale, row.limit),
                            })}
                          />
                        ))}
                      </div>
                      <p className="text-sm text-muted-foreground">
                        {tc(locale, "discovery.durationValue", {
                          seconds: formatNumber(locale, Math.round(currentRun.usage.wall_seconds)),
                        })}
                      </p>
                    </div>

                    {exhausted.length > 0 ? (
                      <p className="flex items-center gap-1.5 text-sm text-destructive" role="status">
                        <CircleAlert className="size-4" aria-hidden />
                        {tc(locale, "discovery.limitReached", {
                          dimension: exhausted
                            .map((row) => tc(locale, `discovery.limit.${row.key}` as LaneKey))
                            .join(", "),
                        })}
                      </p>
                    ) : null}

                    {currentRun.stop_actor ? (
                      <div className="grid gap-1 text-sm">
                        <p>
                          {tc(locale, "discovery.stoppedBy", {
                            actor: tc(locale, `discovery.stopActor.${currentRun.stop_actor}` as LaneKey),
                          })}
                        </p>
                        {currentRun.stop_reason ? (
                          <p className="text-muted-foreground">
                            {tc(locale, "discovery.stopReason", { reason: currentRun.stop_reason })}
                          </p>
                        ) : null}
                      </div>
                    ) : null}

                    {controlErrorText || executeFailedId ? (
                      <p className="flex items-center gap-1.5 text-sm text-destructive" role="alert" data-testid="discovery-control-error">
                        <CircleAlert className="size-4" aria-hidden />
                        {executeFailedId ? tc(locale, "discovery.executionUnconfirmed") : controlErrorText}
                      </p>
                    ) : null}

                    {currentRun.status === "queued" ? (
                      <p className="text-sm text-muted-foreground">{tc(locale, "discovery.queuedSources")}</p>
                    ) : null}
                    <div className="flex flex-wrap gap-2">
                      {currentRun.status === "queued" || (executeFailedId === currentRun.id && currentRun.status === "active") ? (
                        <Button variant="outline" disabled={busy !== null || retrying || executionPendingId === currentRun.id} onClick={() => void retryExecution()}>
                          <RefreshCw aria-hidden />
                          {tc(locale, executeFailedId ? "discovery.retryExecution" : "discovery.startQueued")}
                        </Button>
                      ) : null}
                      {currentRun.status === "active" ? (
                        <Button
                          variant="outline"
                          className="min-h-11 sm:min-h-8"
                          disabled={busy !== null || retrying}
                          onClick={() => control("pause")}
                        >
                          <Pause aria-hidden />
                          {busy === "pause" ? tc(locale, "discovery.working") : tc(locale, "discovery.pause")}
                        </Button>
                      ) : null}
                      {currentRun.status === "paused" ? (
                        <Button
                          variant="outline"
                          className="min-h-11 sm:min-h-8"
                          disabled={busy !== null || retrying || executionPendingId === currentRun.id}
                          onClick={() => control("resume")}
                        >
                          <Play aria-hidden />
                          {busy === "resume" ? tc(locale, "discovery.working") : tc(locale, "discovery.resume")}
                        </Button>
                      ) : null}
                      {!isTerminal(currentRun.status) ? (
                        <Button
                          variant="destructive"
                          ref={stopButton}
                          className="min-h-11 sm:min-h-8"
                          disabled={busy !== null}
                          onClick={() => setStopOpen(true)}
                        >
                          <Square aria-hidden />
                          {tc(locale, "discovery.stop")}
                        </Button>
                      ) : null}
                    </div>
                  </div>
                ) : (
                  <div data-testid="discovery-no-run">
                    <EmptyState
                      icon={Compass}
                      title={tc(locale, "discovery.noRunTitle")}
                      description={tc(locale, "discovery.noRunBody")}
                    />
                  </div>
                )}
              </CardContent>
            </Card>

            <Card id="discovery-start" tabIndex={-1}>
              <CardHeader>
                <CardTitle>
                  <h2 className="text-base font-semibold">{tc(locale, "discovery.startTitle")}</h2>
                </CardTitle>
                <CardDescription>{tc(locale, "discovery.startDescription")}</CardDescription>
              </CardHeader>
              <CardContent>
                <form
                  className="grid gap-4"
                  onSubmit={(event) => {
                    event.preventDefault();
                    void startRun();
                  }}
                >
                  <div className="grid gap-1.5">
                    <Label htmlFor="discovery-mode">{tc(locale, "discovery.mode")}</Label>
                    <Select dir={locale === "he" ? "rtl" : "ltr"} value={mode} onValueChange={(value) => setMode(value as RunMode)}>
                      <SelectTrigger id="discovery-mode" className="w-full min-h-11 sm:min-h-8" aria-label={tc(locale, "discovery.mode")}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {MODES.map((option) => (
                          <SelectItem key={option} value={option}>
                            {tc(locale, option === "lite" ? "discovery.modeLite" : "discovery.modeStandard")}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>

                  <fieldset className="grid gap-3">
                    <legend className="mb-1 text-sm font-medium">{tc(locale, "discovery.limits")}</legend>
                    <div className="grid gap-3 sm:grid-cols-3">
                      <div className="grid gap-1.5">
                        <Label htmlFor="discovery-wall">{tc(locale, "discovery.maxWallSeconds")}</Label>
                        <Input
                          id="discovery-wall"
                          inputMode="numeric"
                          value={wallLimit}
                          onChange={(event) => setWallLimit(event.target.value)}
                          className="min-h-11 sm:min-h-8"
                        />
                      </div>
                      <div className="grid gap-1.5">
                        <Label htmlFor="discovery-network">{tc(locale, "discovery.maxNetworkCalls")}</Label>
                        <Input
                          id="discovery-network"
                          inputMode="numeric"
                          value={networkLimit}
                          onChange={(event) => setNetworkLimit(event.target.value)}
                          className="min-h-11 sm:min-h-8"
                        />
                      </div>
                      <div className="grid gap-1.5">
                        <Label htmlFor="discovery-tokens">{tc(locale, "discovery.maxTokens")}</Label>
                        <Input
                          id="discovery-tokens"
                          inputMode="numeric"
                          value={tokenLimit}
                          onChange={(event) => setTokenLimit(event.target.value)}
                          className="min-h-11 sm:min-h-8"
                        />
                      </div>
                    </div>
                  </fieldset>

                  {startState === "invalid" ? (
                    <p className="text-sm text-destructive" role="alert" data-testid="discovery-limits-error">
                      {tc(locale, "discovery.limitsInvalid", {
                        wallMin: WALL_MIN,
                        wallMax: WALL_MAX,
                        networkMin: NETWORK_MIN,
                        networkMax: NETWORK_MAX,
                        tokenMin: TOKENS_MIN,
                        tokenMax: TOKENS_MAX,
                      })}
                    </p>
                  ) : null}
                  {startState === "failed" ? (
                    <p className="text-sm text-destructive" role="alert">
                      {tc(locale, "discovery.startFailed")}
                    </p>
                  ) : null}

                  <div className="flex flex-wrap gap-2">
                    <Button type="submit" className="min-h-11 sm:min-h-8" disabled={startState === "starting" || busy !== null || retrying || (currentRun !== null && !isTerminal(currentRun.status))}>
                      <Play aria-hidden />
                      {startState === "starting"
                        ? tc(locale, "discovery.starting")
                        : tc(locale, "discovery.startRun")}
                    </Button>
                    <Button
                      type="button"
                      variant="secondary"
                      className="min-h-11 sm:min-h-8"
                      disabled={startState === "starting" || busy !== null || retrying || (currentRun !== null && !isTerminal(currentRun.status))}
                      onClick={startWithDefaults}
                      data-testid="discovery-start-defaults"
                    >
                      <Play aria-hidden />
                      {tc(locale, "discovery.startDefaults")}
                    </Button>
                  </div>
                </form>
              </CardContent>
            </Card>

            <Card id="discovery-history" tabIndex={-1} data-testid="discovery-history">
              <CardHeader>
                <CardTitle>
                  <h2 className="text-base font-semibold">{tc(locale, "discovery.historyTitle")}</h2>
                </CardTitle>
                <CardDescription>{tc(locale, "discovery.historyDescription")}</CardDescription>
              </CardHeader>
              <CardContent className="grid gap-4">
                <div className="flex flex-wrap items-end gap-3">
                  <div className="grid gap-1.5">
                    <Label htmlFor="discovery-filter">{tc(locale, "discovery.filterStatus")}</Label>
                    <Select dir={locale === "he" ? "rtl" : "ltr"}
                      value={filter}
                      onValueChange={(value) => {
                        setFilter(value as RunStatus | "all");
                        setPage(1);
                      }}
                    >
                      <SelectTrigger id="discovery-filter" className="w-full min-h-11 sm:min-h-8" aria-label={tc(locale, "discovery.filterStatus")}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="all">{tc(locale, "discovery.filterAll")}</SelectItem>
                        {RUN_STATUSES.map((status) => (
                          <SelectItem key={status} value={status}>
                            {statusLabel(locale, status)}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  {history ? (
                    <p className="text-sm text-muted-foreground" role="status">
                      {tc(locale, "discovery.total", { total: formatNumber(locale, history.total) })}
                    </p>
                  ) : null}
                </div>

                {historyState === "error" ? (
                  <p className="text-sm text-destructive" role="alert" data-testid="discovery-history-error">
                    {tc(locale, "discovery.historyError")}
                  </p>
                ) : null}

                {`${filter}:${page}:${reloadToken}` !== settledHistoryKey && !history ? (
                  <Skeleton className="h-32 w-full" />
                ) : null}

                {history ? (
                  history.items.length === 0 ? (
                    <p className="text-sm text-muted-foreground" data-testid="discovery-history-empty">
                      {tc(locale, "discovery.historyEmpty")}
                    </p>
                  ) : (
                    <Table className="agent-responsive">
                      <TableHeader>
                        <TableRow>
                          <TableHead>{tc(locale, "discovery.columnRun")}</TableHead>
                          <TableHead>{tc(locale, "discovery.columnStatus")}</TableHead>
                          <TableHead>{tc(locale, "discovery.columnStarted")}</TableHead>
                          <TableHead>{tc(locale, "discovery.columnUsage")}</TableHead>
                          <TableHead className="text-end">
                            <span className="sr-only">{tc(locale, "discovery.logsTitle")}</span>
                          </TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {history.items.map((run) => (
                          <TableRow key={run.id} data-selected={logRunId === run.id ? "true" : undefined}>
                            <TableCell data-label={tc(locale, "discovery.columnRun")} className="font-mono text-xs">{shortId(run.id)}</TableCell>
                            <TableCell data-label={tc(locale, "discovery.columnStatus")}>
                              <Badge variant={statusVariant(run.status)}>{statusLabel(locale, run.status)}</Badge>
                            </TableCell>
                            <TableCell data-label={tc(locale, "discovery.columnStarted")}>
                              {run.started_at ? dateLabel(locale, run.started_at) : tc(locale, "discovery.never")}
                            </TableCell>
                            <TableCell data-label={tc(locale, "discovery.columnUsage")} className="tabular-nums">
                              {formatNumber(locale, run.usage.network_calls)} / {formatNumber(locale, run.usage.tokens)}
                            </TableCell>
                            <TableCell className="text-end">
                              <Button
                                variant="ghost"
                                size="sm"
                                className="min-h-11 sm:min-h-7"
                                aria-label={tc(locale, "discovery.viewLog", { id: shortId(run.id) })}
                                aria-pressed={logRunId === run.id}
                                aria-controls="discovery-logs"
                                onClick={() => {
                                  selectLogRun(run.id);
                                  document.getElementById("discovery-logs")?.focus();
                                }}
                              >
                                {tc(locale, "discovery.logsTitle")}
                              </Button>
                            </TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  )
                ) : null}

                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="text-sm text-muted-foreground">
                    {tc(locale, "discovery.page", {
                      page: formatNumber(locale, page),
                      pages: formatNumber(locale, pages),
                    })}
                  </p>
                  <div className="flex gap-2">
                    <Button
                      variant="outline"
                      className="min-h-11 sm:min-h-8"
                      disabled={page <= 1 || historyState === "loading"}
                      onClick={() => setPage((value) => Math.max(1, value - 1))}
                    >
                      {tc(locale, "discovery.previous")}
                    </Button>
                    <Button
                      variant="outline"
                      className="min-h-11 sm:min-h-8"
                      disabled={page >= pages || historyState === "loading"}
                      onClick={() => setPage((value) => Math.min(pages, value + 1))}
                    >
                      {tc(locale, "discovery.next")}
                    </Button>
                  </div>
                </div>
              </CardContent>
            </Card>

            <Card id="discovery-logs" tabIndex={-1} data-testid="discovery-logs">
              <CardHeader>
                <CardTitle>
                  <h2 className="text-base font-semibold">{logTitle}</h2>
                </CardTitle>
                <CardDescription>{tc(locale, "discovery.logsDescription")}</CardDescription>
              </CardHeader>
              <CardContent className="grid gap-4">
                {logRunId && (
                  <SelectedRunJobs key={logRunId} runId={logRunId} locale={locale}
                    revision={logRun?.id === logRunId ? logRun.updated_at : ""} />
                )}
                {logRunId ? (
                  <div className="flex flex-wrap items-center gap-2" data-testid="discovery-log-status">
                    {logState === "offline" ? (
                      <span className="flex items-center gap-1.5 text-sm text-destructive" role="status">
                        <WifiOff className="size-4" aria-hidden />
                        {tc(locale, "discovery.logsOffline")}
                      </span>
                    ) : logState === "live" ? (
                      <span className="flex items-center gap-1.5 text-sm text-muted-foreground" role="status">
                        <CircleCheck className="size-4" aria-hidden />
                        {tc(locale, "discovery.logsLive")}
                      </span>
                    ) : (
                      <span className="text-sm text-muted-foreground" role="status">
                        {tc(locale, "discovery.logsLoading")}
                      </span>
                    )}
                    {logRun && logRun.id === logRunId ? (
                      <Badge variant={statusVariant(logRun.status)}>{statusLabel(locale, logRun.status)}</Badge>
                    ) : null}
                  </div>
                ) : null}

                {!logRunId ? (
                  <p className="text-sm text-muted-foreground">{tc(locale, "discovery.logsNeedRun")}</p>
                ) : logState === "loading" && events.length === 0 ? (
                  <Skeleton className="h-24 w-full" />
                ) : events.length === 0 ? (
                  <p className="text-sm text-muted-foreground" data-testid="discovery-events-empty">
                    {tc(locale, "discovery.logsEmpty")}
                  </p>
                ) : (
                  <ol key={logRunId} className="grid list-none gap-0 rounded-lg border border-border/70 bg-background/40 px-3 p-0" data-testid="discovery-events">
                    {events.map((event) => {
                      const detail = eventDetail(locale, event);
                      return (
                        <li
                          key={`${event.run_id}-${event.sequence}`}
                          className="grid gap-1 border-b py-2 last:border-b-0 sm:grid-cols-[4rem_10rem_10rem_1fr] sm:items-baseline sm:gap-3"
                          data-severity={event.severity}
                          data-kind={event.kind}
                        >
                          <span className="font-mono text-xs text-muted-foreground" data-testid="discovery-event-sequence">
                            #{event.sequence}
                          </span>
                          <time className="text-xs text-muted-foreground" dateTime={event.created_at}>
                            {dateLabel(locale, event.created_at)}
                          </time>
                          <span className="flex items-center gap-2 text-sm font-medium">
                            <span
                              aria-hidden
                              className={`size-2 shrink-0 rounded-full ${EVENT_DOT[event.kind] ?? "bg-muted-foreground"}`}
                            />
                            {eventKindLabel(locale, event.kind)}
                          </span>
                          <span className="whitespace-pre-line text-sm text-muted-foreground">{detail ?? ""}</span>
                        </li>
                      );
                    })}
                  </ol>
                )}
              </CardContent>
            </Card>

            <Card id="discovery-schedule" tabIndex={-1} data-testid="discovery-schedule">
              <CardHeader>
                <CardTitle>
                  <h2 className="text-base font-semibold">{tc(locale, "discovery.scheduleTitle")}</h2>
                </CardTitle>
                <CardDescription>{tc(locale, "discovery.scheduleDescription")}</CardDescription>
              </CardHeader>
              <CardContent className="grid gap-4">
                <div className="flex items-center gap-3">
                  <Switch
                    id="discovery-schedule-enabled"
                    checked={scheduleEnabled}
                    onCheckedChange={setScheduleEnabled}
                    aria-label={tc(locale, "discovery.scheduleEnabled")}
                  />
                  <Label htmlFor="discovery-schedule-enabled">
                    {tc(locale, "discovery.scheduleEnabled")}
                  </Label>
                </div>

                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="grid gap-1.5">
                    <Label htmlFor="discovery-cadence">{tc(locale, "discovery.scheduleCadence")}</Label>
                    <Select dir={locale === "he" ? "rtl" : "ltr"} value={cadence} onValueChange={setCadence}>
                      <SelectTrigger id="discovery-cadence" className="w-full min-h-11 sm:min-h-8" aria-label={tc(locale, "discovery.scheduleCadence")}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {CADENCES.map((option) => (
                          <SelectItem key={option.seconds} value={String(option.seconds)}>
                            {tc(locale, option.key)}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="grid gap-1.5">
                    <Label htmlFor="discovery-schedule-mode">{tc(locale, "discovery.mode")}</Label>
                    <Select dir={locale === "he" ? "rtl" : "ltr"} value={scheduleMode} onValueChange={(value) => setScheduleMode(value as RunMode)}>
                      <SelectTrigger id="discovery-schedule-mode" className="w-full min-h-11 sm:min-h-8" aria-label={tc(locale, "discovery.mode")}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {MODES.map((option) => (
                          <SelectItem key={option} value={option}>
                            {tc(locale, option === "lite" ? "discovery.modeLite" : "discovery.modeStandard")}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                </div>

                {schedule ? (
                  <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
                    <div className="grid gap-0.5">
                      <dt className="text-xs text-muted-foreground">{tc(locale, "discovery.nextRun")}</dt>
                      <dd>{schedule.next_run_at ? dateLabel(locale, schedule.next_run_at) : tc(locale, "discovery.never")}</dd>
                    </div>
                    <div className="grid gap-0.5">
                      <dt className="text-xs text-muted-foreground">{tc(locale, "discovery.lastRun")}</dt>
                      <dd>{schedule.last_run_at ? dateLabel(locale, schedule.last_run_at) : tc(locale, "discovery.never")}</dd>
                    </div>
                  </dl>
                ) : null}

                <div className="flex flex-wrap items-center gap-3">
                  <Button
                    className="min-h-11 sm:min-h-8"
                    disabled={!scheduleDirty || scheduleStatus.kind === "saving"}
                    onClick={() => void saveSchedule()}
                  >
                    {scheduleStatus.kind === "saving"
                      ? tc(locale, "discovery.scheduleSaving")
                      : tc(locale, "discovery.saveSchedule")}
                  </Button>
                  {scheduleStatus.kind === "saved" ? (
                    <p className="flex items-center gap-1.5 text-sm" role="status" data-testid="discovery-schedule-status">
                      <CircleCheck className="size-4" aria-hidden />
                      {tc(locale, "discovery.scheduleSaved")}
                    </p>
                  ) : null}
                  {scheduleStatus.kind === "error" ? (
                    <p className="flex items-center gap-1.5 text-sm text-destructive" role="alert" data-testid="discovery-schedule-status">
                      <CircleAlert className="size-4" aria-hidden />
                      {tc(locale, "discovery.scheduleFailed")}
                    </p>
                  ) : null}
                </div>

                {schedule ? (
                  <div className="grid gap-2">
                    <h3 className="text-sm font-medium">{tc(locale, "discovery.triggersTitle")}</h3>
                    {schedule.triggers.length === 0 ? (
                      <p className="text-sm text-muted-foreground">{tc(locale, "discovery.triggersEmpty")}</p>
                    ) : (
                      <ul className="grid list-none gap-1 p-0 text-sm">
                        {schedule.triggers.slice(0, 5).map((trigger) => (
                          <li key={`${trigger.run_id}-${trigger.at}`} className="flex flex-wrap gap-2">
                            <time dateTime={trigger.at} className="text-muted-foreground">
                              {dateLabel(locale, trigger.at)}
                            </time>
                            <span className="font-mono text-xs">{shortId(trigger.run_id)}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                ) : null}
              </CardContent>
            </Card>
          </div>
        ) : null}
      </div>

      <Dialog open={stopOpen} onOpenChange={setStopOpen}>
        <DialogContent onCloseAutoFocus={(event) => {
          event.preventDefault();
          (stopButton.current ?? currentSummary.current)?.focus();
        }}>
          <DialogHeader>
            <DialogTitle>{tc(locale, "discovery.stopTitle")}</DialogTitle>
            <DialogDescription>{tc(locale, "discovery.stopBody")}</DialogDescription>
          </DialogHeader>
          <div className="grid gap-1.5">
            <Label htmlFor="discovery-stop-reason">{tc(locale, "discovery.stopReasonLabel")}</Label>
            <Input
              id="discovery-stop-reason"
              value={stopReason}
              maxLength={500}
              onChange={(event) => setStopReason(event.target.value)}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" className="min-h-11" onClick={() => setStopOpen(false)}>
              {tc(locale, "discovery.stopCancel")}
            </Button>
            <Button
              variant="destructive"
              className="min-h-11"
              disabled={busy === "stop"}
              onClick={() => void control("stop")}
            >
              {busy === "stop" ? tc(locale, "discovery.working") : tc(locale, "discovery.stopConfirm")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );

  if (embedded) {
    return body;
  }

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, "/discovery")}
    >
      {body}
    </AppShell>
  );
}
