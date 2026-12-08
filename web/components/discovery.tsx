"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  CircleAlert,
  CircleCheck,
  Compass,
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
import { Progress } from "@/components/ui/progress";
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
import { formatDate, formatNumber, localePath, t, type Locale, type MessageValues } from "@/i18n";
import { useAccount } from "@/lib/account";
import { API_BASE } from "@/lib/api-base";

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
    finished_at: optionalString(value.finished_at),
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
    if (!event) {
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

function UsageMeter({
  locale,
  label,
  used,
  limit,
}: {
  locale: Locale;
  label: string;
  used: number;
  limit: number;
}) {
  const ratio = limit > 0 ? used / limit : used > 0 ? 1 : 0;
  const percent = Math.max(0, Math.min(100, ratio * 100));
  const rounded = Math.round(used);
  return (
    <div className="grid gap-1.5">
      <div className="flex flex-wrap items-baseline justify-between gap-2 text-sm">
        <span className="font-medium">{label}</span>
        <span className="text-muted-foreground tabular-nums">
          {tc(locale, "discovery.usageValue", {
            used: formatNumber(locale, rounded),
            limit: formatNumber(locale, limit),
          })}
        </span>
      </div>
      <Progress
        value={percent}
        aria-label={`${label}: ${percent.toFixed(0)}%`}
        aria-valuetext={tc(locale, "discovery.usageValue", {
          used: formatNumber(locale, rounded),
          limit: formatNumber(locale, limit),
        })}
      />
    </div>
  );
}

export default function DiscoveryPage({ locale }: { locale: Locale }) {
  const account = useAccount();

  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [reloadToken, setReloadToken] = useState(0);

  const [currentRun, setCurrentRun] = useState<RunView | null>(null);
  const [history, setHistory] = useState<HistoryView | null>(null);
  const [historyState, setHistoryState] = useState<"loading" | "ready" | "error">("loading");
  const [filter, setFilter] = useState<RunStatus | "all">("all");
  const [page, setPage] = useState(1);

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

  const [logRunId, setLogRunId] = useState<string | null>(null);
  const [logRun, setLogRun] = useState<RunView | null>(null);
  const [events, setEvents] = useState<EventView[]>([]);
  const [logState, setLogState] = useState<LogState>("idle");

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
        setHistory((previous) => previous ?? nextHistory);
        setHistoryState("ready");
        setCurrentRun((previous) => previous ?? pickCurrent(nextHistory.items));
        setLogRunId((previous) => previous ?? pickCurrent(nextHistory.items)?.id ?? null);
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
  }, [reloadToken]);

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
    setHistoryState("loading");
    fetchJson(`/discovery/runs?${query.toString()}`, { signal: controller.signal })
      .then((body) => {
        if (cancelled) {
          return;
        }
        const next = parseHistory(body);
        if (!next) {
          setHistoryState("error");
          return;
        }
        setHistory(next);
        setHistoryState("ready");
      })
      .catch((error: unknown) => {
        if (cancelled || isAbort(error)) {
          return;
        }
        setHistoryState("error");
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
      fetchJson(`/discovery/runs/${id}`)
        .then(parseRun)
        .then((run) => {
          if (cancelled || !run || run.id !== id) {
            return;
          }
          setCurrentRun((previous) => (previous?.id === id ? run : previous));
          setHistory((previous) =>
            previous ? { ...previous, items: mergeRun(previous.items, run) } : previous,
          );
          setLogRun((previous) => (previous?.id === id ? run : previous));
        })
        .catch(() => undefined);
    }, RUN_POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [currentRun?.id, currentRun?.status]);

  useEffect(() => {
    if (!logRunId) {
      setEvents([]);
      setLogState("idle");
      return;
    }
    let cancelled = false;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let cursor = 0;

    setEvents([]);
    setLogState("loading");
    setLogRun((previous) => (previous?.id === logRunId ? previous : null));

    const tick = async () => {
      try {
        const body = await fetchJson(
          `/discovery/runs/${logRunId}/events?after=${cursor}`,
          { signal: controller.signal },
        );
        const view = parseEvents(body);
        if (!view) {
          throw new Error("malformed events response");
        }
        if (cancelled) {
          return;
        }
        cursor = view.latest_sequence;
        if (view.events.length > 0) {
          setEvents((previous) => [...previous, ...view.events]);
        }
        setLogRun((previous) => (previous?.id === view.run.id ? view.run : previous));
        setLogState("live");
        if (isTerminal(view.run.status)) {
          return;
        }
        const delay = Math.max(MIN_EVENT_POLL_MS, view.poll_interval_ms);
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

  const applyRun = useCallback((run: RunView) => {
    setCurrentRun(run);
    setHistory((previous) =>
      previous ? { ...previous, items: mergeRun(previous.items, run) } : previous,
    );
  }, []);

  const retry = useCallback(() => {
    setLoadError(false);
    setLoading(true);
    setReloadToken((value) => value + 1);
  }, []);

  const startRun = async () => {
    const wall = parseLimit(wallLimit, WALL_MIN, WALL_MAX);
    const network = parseLimit(networkLimit, NETWORK_MIN, NETWORK_MAX);
    const tokens = parseLimit(tokenLimit, TOKENS_MIN, TOKENS_MAX);
    if (wall === null || network === null || tokens === null) {
      setStartState("invalid");
      return;
    }
    setStartState("starting");
    try {
      const body = await fetchJson(`/discovery/runs`, {
        method: "POST",
        body: JSON.stringify({
          mode,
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
      applyRun(run);
      setLogRunId(run.id);
      setLogRun(run);
      setStartState("idle");
      setControlError(null);
      setReloadToken((value) => value + 1);
      // A queued run does nothing by itself: execute it now so the button has
      // an observable effect instead of silently leaving a queued run behind.
      const executed = await fetchJson(`/discovery/runs/${run.id}/execute`, {
        method: "POST",
      });
      const executedRun = parseRun(executed);
      if (executedRun) {
        applyRun(executedRun);
        setLogRun((previous) => (previous?.id === executedRun.id ? executedRun : previous));
      }
      setReloadToken((value) => value + 1);
    } catch {
      setStartState("failed");
    }
  };

  const control = async (action: ControlAction) => {
    if (!currentRun) {
      return;
    }
    setBusy(action);
    setControlError(null);
    try {
      const reason = action === "stop" ? stopReason.trim() : "";
      const body =
        action === "stop" ? JSON.stringify({ reason: reason.length > 0 ? reason : null }) : undefined;
      const response = await fetchJson(`/discovery/runs/${currentRun.id}/${action}`, {
        method: "POST",
        body,
      });
      const run = parseRun(response);
      if (!run) {
        throw new Error("malformed run response");
      }
      applyRun(run);
      setLogRun((previous) => (previous?.id === run.id ? run : previous));
      if (action === "stop") {
        setStopOpen(false);
        setStopReason("");
      }
    } catch (error) {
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
      setBusy(null);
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
        },
        {
          key: "network",
          label: tc(locale, "discovery.usageNetwork"),
          used: currentRun.usage.network_calls,
          limit: currentRun.limits.max_network_calls,
        },
        {
          key: "tokens",
          label: tc(locale, "discovery.usageTokens"),
          used: currentRun.usage.tokens,
          limit: currentRun.limits.max_tokens,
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

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, "/discovery")}
    >
      <div className="mx-auto grid w-full max-w-5xl gap-6" data-testid="discovery-page">
        <header className="grid gap-2">
          <h1 className="text-2xl font-semibold tracking-tight">{tc(locale, "discovery.title")}</h1>
          <p className="max-w-prose text-sm text-muted-foreground">{tc(locale, "discovery.lede")}</p>
        </header>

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
            <Card data-testid="discovery-current">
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
                      <div className="grid gap-4">
                        {usageRows.map((row) => (
                          <UsageMeter
                            key={row.key}
                            locale={locale}
                            label={row.label}
                            used={row.used}
                            limit={row.limit}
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

                    {controlErrorText ? (
                      <p className="flex items-center gap-1.5 text-sm text-destructive" role="alert" data-testid="discovery-control-error">
                        <CircleAlert className="size-4" aria-hidden />
                        {controlErrorText}
                      </p>
                    ) : null}

                    <div className="flex flex-wrap gap-2">
                      {currentRun.status === "active" ? (
                        <Button
                          variant="outline"
                          className="min-h-11 sm:min-h-8"
                          disabled={busy !== null}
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
                          disabled={busy !== null}
                          onClick={() => control("resume")}
                        >
                          <Play aria-hidden />
                          {busy === "resume" ? tc(locale, "discovery.working") : tc(locale, "discovery.resume")}
                        </Button>
                      ) : null}
                      {!isTerminal(currentRun.status) ? (
                        <Button
                          variant="destructive"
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

            <Card>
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
                    <Select value={mode} onValueChange={(value) => setMode(value as RunMode)}>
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

                  <div>
                    <Button type="submit" className="min-h-11 sm:min-h-8" disabled={startState === "starting"}>
                      <Play aria-hidden />
                      {startState === "starting"
                        ? tc(locale, "discovery.starting")
                        : tc(locale, "discovery.startRun")}
                    </Button>
                  </div>
                </form>
              </CardContent>
            </Card>

            <Card data-testid="discovery-history">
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
                    <Select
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

                {historyState === "loading" && !history ? (
                  <Skeleton className="h-32 w-full" />
                ) : null}

                {history ? (
                  history.items.length === 0 ? (
                    <p className="text-sm text-muted-foreground" data-testid="discovery-history-empty">
                      {tc(locale, "discovery.historyEmpty")}
                    </p>
                  ) : (
                    <Table>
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
                            <TableCell className="font-mono text-xs">{shortId(run.id)}</TableCell>
                            <TableCell>
                              <Badge variant={statusVariant(run.status)}>{statusLabel(locale, run.status)}</Badge>
                            </TableCell>
                            <TableCell>
                              {run.started_at ? dateLabel(locale, run.started_at) : tc(locale, "discovery.never")}
                            </TableCell>
                            <TableCell className="tabular-nums">
                              {formatNumber(locale, run.usage.network_calls)} / {formatNumber(locale, run.usage.tokens)}
                            </TableCell>
                            <TableCell className="text-end">
                              <Button
                                variant="ghost"
                                size="sm"
                                className="min-h-11 sm:min-h-7"
                                aria-label={tc(locale, "discovery.viewLog", { id: shortId(run.id) })}
                                aria-pressed={logRunId === run.id}
                                onClick={() => setLogRunId(run.id)}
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

            <Card data-testid="discovery-logs">
              <CardHeader>
                <CardTitle>
                  <h2 className="text-base font-semibold">{logTitle}</h2>
                </CardTitle>
                <CardDescription>{tc(locale, "discovery.logsDescription")}</CardDescription>
              </CardHeader>
              <CardContent className="grid gap-4">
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
                    {logRun ? (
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
                  <ol className="grid list-none gap-0 p-0" data-testid="discovery-events">
                    {events.map((event) => {
                      const detail = eventDetail(locale, event);
                      return (
                        <li
                          key={`${event.run_id}-${event.sequence}`}
                          className="grid gap-1 border-b py-2 last:border-b-0 sm:grid-cols-[4rem_10rem_10rem_1fr] sm:items-baseline sm:gap-3"
                          data-severity={event.severity}
                        >
                          <span className="font-mono text-xs text-muted-foreground" data-testid="discovery-event-sequence">
                            #{event.sequence}
                          </span>
                          <time className="text-xs text-muted-foreground" dateTime={event.created_at}>
                            {dateLabel(locale, event.created_at)}
                          </time>
                          <span className="text-sm font-medium">
                            {eventKindLabel(locale, event.kind)}
                          </span>
                          <span className="text-sm text-muted-foreground">{detail ?? ""}</span>
                        </li>
                      );
                    })}
                  </ol>
                )}
              </CardContent>
            </Card>

            <Card data-testid="discovery-schedule">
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
                    <Select value={cadence} onValueChange={setCadence}>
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
                    <Select value={scheduleMode} onValueChange={(value) => setScheduleMode(value as RunMode)}>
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
        <DialogContent>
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
    </AppShell>
  );
}
