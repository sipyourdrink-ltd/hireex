"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import {
  Bell,
  BellOff,
  CheckCheck,
  CircleAlert,
  Clock,
  MailX,
  MailOpen,
  SlidersHorizontal,
  RefreshCw,
  Trash2,
} from "lucide-react";

import { inboxCopy } from "@/lib/agent-refinement";
import laneCopy from "@/messages/lanes/account.json";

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
import { formatDate, localePath, type Locale, type MessageValues } from "@/i18n";
import { useAccount } from "@/lib/account";
import { API_BASE } from "@/lib/api-base";
import { linkRel } from "@/components/source-credit";

const PAGE_LIMIT = 20;
const TOPICS = ["good_match", "alerts", "digest"] as const;
const DIGEST_FREQUENCIES = ["off", "daily", "weekly"] as const;
const POLL_MS = 20_000;

type Topic = (typeof TOPICS)[number];
type DigestFrequency = (typeof DIGEST_FREQUENCIES)[number];
type LaneKey = keyof (typeof laneCopy)["en"];
type LoadStatus = "loading" | "ready" | "error";
type StreamMode = "live" | "polling";

/**
 * Reports whether this browser can use server-sent events. The server
 * snapshot and the hydrating render are both "polling", so the initial
 * HTML ("Checking periodically") hydrates without a mismatch; after
 * hydration React re-reads the client snapshot and flips it to "live"
 * only on SSE-capable browsers. No effect, no synchronous setState:
 * the upgrade travels through the external-store machinery.
 */
function useSseAvailable(): boolean {
  return useSyncExternalStore(
    DO_NOTHING_SUBSCRIBE,
    () => typeof EventSource !== "undefined",
    () => false,
  );
}

const DO_NOTHING_SUBSCRIBE = () => () => undefined;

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

class ApiError extends Error {
  readonly status: number;
  readonly detail: string | null;

  constructor(status: number, detail: string | null) {
    super(`request failed with ${status}`);
    this.status = status;
    this.detail = detail;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isAbort(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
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
    const detail = isRecord(body) ? optionalString(body.detail) : null;
    throw new ApiError(response.status, detail);
  }
  return body;
}

/* ------------------------------------------------------------------ types */

type Notification = {
  id: string;
  topic: string;
  title: string;
  body: string;
  link: string | null;
  delivery_state: string;
  email_state: string;
  deliver_after: string;
  created_at: string;
  read_at: string | null;
};

type NotificationPage = {
  items: Notification[];
  unread: number;
  next_cursor: string | null;
};

type TopicPreference = { in_app: boolean; email: boolean };

type NotificationPreferences = {
  topics: Record<Topic, TopicPreference>;
  quiet_hours: {
    start_minute: number | null;
    end_minute: number | null;
    timezone: string;
  };
  digest_frequency: DigestFrequency;
  email_address: string | null;
};

type EmailStatus = { configured: boolean; state: string };

/* --------------------------------------------------------------- parsers */

function parseNotification(value: unknown): Notification | null {
  if (
    !isRecord(value) ||
    typeof value.id !== "string" ||
    typeof value.topic !== "string" ||
    typeof value.title !== "string" ||
    typeof value.body !== "string" ||
    typeof value.created_at !== "string"
  ) {
    return null;
  }
  return {
    id: value.id,
    topic: value.topic,
    title: value.title,
    body: value.body,
    link: optionalString(value.link),
    delivery_state:
      typeof value.delivery_state === "string" ? value.delivery_state : "delivered",
    email_state: typeof value.email_state === "string" ? value.email_state : "not_requested",
    deliver_after: typeof value.deliver_after === "string" ? value.deliver_after : value.created_at,
    created_at: value.created_at,
    read_at: optionalString(value.read_at),
  };
}

function parsePage(value: unknown): NotificationPage | null {
  if (
    !isRecord(value) ||
    !Array.isArray(value.items) ||
    typeof value.unread !== "number"
  ) {
    return null;
  }
  const items: Notification[] = [];
  for (const entry of value.items) {
    const item = parseNotification(entry);
    if (!item) {
      return null;
    }
    items.push(item);
  }
  return { items, unread: value.unread, next_cursor: optionalString(value.next_cursor) };
}

function parseTopics(value: unknown): Record<Topic, TopicPreference> | null {
  const result = {} as Record<Topic, TopicPreference>;
  for (const topic of TOPICS) {
    const entry = isRecord(value) ? value[topic] : null;
    if (!isRecord(entry)) {
      return null;
    }
    if (typeof entry.in_app !== "boolean" || typeof entry.email !== "boolean") {
      return null;
    }
    result[topic] = { in_app: entry.in_app, email: entry.email };
  }
  return result;
}

function parsePreferences(value: unknown): NotificationPreferences | null {
  if (!isRecord(value) || !isRecord(value.quiet_hours)) {
    return null;
  }
  const topics = parseTopics(value.topics);
  if (!topics) {
    return null;
  }
  const quiet = value.quiet_hours;
  const start =
    quiet.start_minute === null || typeof quiet.start_minute === "number"
      ? (quiet.start_minute as number | null)
      : null;
  const end =
    quiet.end_minute === null || typeof quiet.end_minute === "number"
      ? (quiet.end_minute as number | null)
      : null;
  const frequency = DIGEST_FREQUENCIES.includes(
    value.digest_frequency as DigestFrequency,
  )
    ? (value.digest_frequency as DigestFrequency)
    : "off";
  return {
    topics,
    quiet_hours: {
      start_minute: start,
      end_minute: end,
      timezone: typeof quiet.timezone === "string" ? quiet.timezone : "UTC",
    },
    digest_frequency: frequency,
    email_address: optionalString(value.email_address),
  };
}

function parseEmailStatus(value: unknown): EmailStatus | null {
  if (!isRecord(value) || typeof value.configured !== "boolean") {
    return null;
  }
  return {
    configured: value.configured,
    state: typeof value.state === "string" ? value.state : "unavailable",
  };
}

function parseUnread(value: unknown): number | null {
  return isRecord(value) && typeof value.unread === "number" ? value.unread : null;
}

/* --------------------------------------------------------------- helpers */

function minuteToTime(minute: number | null): string {
  if (minute === null) {
    return "";
  }
  const hour = Math.floor(minute / 60);
  const rest = minute % 60;
  return `${String(hour).padStart(2, "0")}:${String(rest).padStart(2, "0")}`;
}

function timeToMinute(value: string): number | null {
  const match = /^(\d{2}):(\d{2})$/.exec(value);
  if (!match) {
    return null;
  }
  const hour = Number(match[1]);
  const minute = Number(match[2]);
  if (hour > 23 || minute > 59) {
    return null;
  }
  return hour * 60 + minute;
}

function defaultTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

function topicLabelKey(topic: string): LaneKey {
  return (TOPICS as readonly string[]).includes(topic)
    ? (`notifications.topic.${topic}` as LaneKey)
    : ("notifications.topic.good_match" as LaneKey);
}

function dateLabel(locale: Locale, iso: string): string {
  return formatDate(locale, new Date(iso), { dateStyle: "medium", timeStyle: "short" });
}

function dashboardHref(locale: Locale, path: string): string {
  return localePath(locale, path);
}

/* ------------------------------------------------------------- fragments */

function SidebarError({
  title,
  body,
  retryLabel,
  onRetry,
  testId,
}: {
  title: string;
  body: string;
  retryLabel: string;
  onRetry: () => void;
  testId: string;
}) {
  return (
    <Card role="alert" data-testid={testId}>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        <CardDescription>{body}</CardDescription>
      </CardHeader>
      <CardFooter>
        <Button className="min-h-11 sm:min-h-8" onClick={onRetry}>
          <RefreshCw aria-hidden />
          {retryLabel}
        </Button>
      </CardFooter>
    </Card>
  );
}

/* ------------------------------------------------------------ preferences */

function PreferencesSection({ locale }: { locale: Locale }) {
  const [status, setStatus] = useState<LoadStatus>("loading");
  const [reloadToken, setReloadToken] = useState(0);
  const [emailStatus, setEmailStatus] = useState<EmailStatus | null>(null);

  const [topics, setTopics] = useState<Record<Topic, TopicPreference> | null>(null);
  const [digest, setDigest] = useState<DigestFrequency>("off");
  const [quietEnabled, setQuietEnabled] = useState(false);
  const [quietStart, setQuietStart] = useState("22:00");
  const [quietEnd, setQuietEnd] = useState("07:00");
  const [timezone, setTimezone] = useState(defaultTimezone);
  const [email, setEmail] = useState("");

  const [saving, setSaving] = useState(false);
  const [saveState, setSaveState] = useState<"idle" | "saved" | "error" | "invalidTime">(
    "idle",
  );
  const [autoState, setAutoState] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const baselineRef = useRef<{
    quiet: { start: string; end: string; timezone: string; enabled: boolean };
    email: string;
  } | null>(null);
  const autoSeqRef = useRef(0);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    Promise.all([
      fetchJson("/notifications/settings", { signal: controller.signal }),
      fetchJson("/notifications/email-status", { signal: controller.signal }).catch(
        () => null,
      ),
    ])
      .then(([settingsBody, statusBody]) => {
        if (cancelled) {
          return;
        }
        const parsed = parsePreferences(settingsBody);
        if (!parsed) {
          setStatus("error");
          return;
        }
        setTopics(parsed.topics);
        setDigest(parsed.digest_frequency);
        const quiet = parsed.quiet_hours;
        setQuietEnabled(quiet.start_minute !== null && quiet.end_minute !== null);
        setQuietStart(minuteToTime(quiet.start_minute) || "22:00");
        setQuietEnd(minuteToTime(quiet.end_minute) || "07:00");
        setTimezone(quiet.timezone || defaultTimezone());
        setEmail(parsed.email_address ?? "");
        baselineRef.current = {
          quiet: {
            start: minuteToTime(quiet.start_minute) || "22:00",
            end: minuteToTime(quiet.end_minute) || "07:00",
            timezone: quiet.timezone || defaultTimezone(),
            enabled: quiet.start_minute !== null && quiet.end_minute !== null,
          },
          email: parsed.email_address ?? "",
        };
        setEmailStatus(statusBody ? parseEmailStatus(statusBody) : null);
        setStatus("ready");
      })
      .catch((error: unknown) => {
        if (cancelled || isAbort(error)) {
          return;
        }
        setStatus("error");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [reloadToken]);

  const emailConfigured = emailStatus?.configured ?? false;

  const autosave = async (
    nextTopics: Record<Topic, TopicPreference>,
    nextDigest: DigestFrequency,
    rollbackTopics: Record<Topic, TopicPreference>,
    rollbackDigest: DigestFrequency,
  ) => {
    const sequence = ++autoSeqRef.current;
    setAutoState("saving");
    const baseline = baselineRef.current ?? {
      quiet: { start: quietStart, end: quietEnd, timezone, enabled: quietEnabled },
      email,
    };
    let startMinute: number | null = null;
    let endMinute: number | null = null;
    if (baseline.quiet.enabled) {
      startMinute = timeToMinute(baseline.quiet.start);
      endMinute = timeToMinute(baseline.quiet.end);
      if (startMinute === null || endMinute === null) {
        setTopics(rollbackTopics);
        setDigest(rollbackDigest);
        setAutoState("error");
        return;
      }
    }
    try {
      const body = await fetchJson("/notifications/settings", {
        method: "PUT",
        body: JSON.stringify({
          topics: nextTopics,
          quiet_hours: {
            start_minute: startMinute,
            end_minute: endMinute,
            timezone: baseline.quiet.timezone.trim() || "UTC",
          },
          digest_frequency: nextDigest,
          email_address: baseline.email.trim() === "" ? null : baseline.email.trim(),
        }),
      });
      const parsed = parsePreferences(body);
      if (sequence !== autoSeqRef.current) {
        return;
      }
      if (parsed) {
        setTopics(parsed.topics);
        setDigest(parsed.digest_frequency);
        baselineRef.current = {
          quiet: {
            start: baseline.quiet.start,
            end: baseline.quiet.end,
            timezone: parsed.quiet_hours.timezone || defaultTimezone(),
            enabled: baseline.quiet.enabled,
          },
          email: parsed.email_address ?? baseline.email,
        };
      }
      setAutoState("saved");
    } catch {
      if (sequence !== autoSeqRef.current) {
        return;
      }
      setTopics(rollbackTopics);
      setDigest(rollbackDigest);
      setAutoState("error");
    }
  };

  const toggleTopic = (topic: Topic, channel: keyof TopicPreference) => {
    if (!topics) {
      return;
    }
    const previous = topics;
    const next = {
      ...topics,
      [topic]: { ...topics[topic], [channel]: !topics[topic][channel] },
    };
    setTopics(next);
    void autosave(next, digest, previous, digest);
  };

  const changeDigest = (next: DigestFrequency) => {
    if (!topics) {
      return;
    }
    const previous = digest;
    setDigest(next);
    void autosave(topics, next, topics, previous);
  };

  const save = async () => {
    if (!topics) {
      return;
    }
    let startMinute: number | null = null;
    let endMinute: number | null = null;
    if (quietEnabled) {
      startMinute = timeToMinute(quietStart);
      endMinute = timeToMinute(quietEnd);
      if (startMinute === null || endMinute === null) {
        setSaveState("invalidTime");
        return;
      }
    }
    setSaveState("idle");
    setSaving(true);
    try {
      const body = await fetchJson("/notifications/settings", {
        method: "PUT",
        body: JSON.stringify({
          topics,
          quiet_hours: {
            start_minute: startMinute,
            end_minute: endMinute,
            timezone: timezone.trim() || "UTC",
          },
          digest_frequency: digest,
          email_address: email.trim() === "" ? null : email.trim(),
        }),
      });
      const parsed = parsePreferences(body);
      if (parsed) {
        setTopics(parsed.topics);
        setDigest(parsed.digest_frequency);
        setEmail(parsed.email_address ?? "");
      }
      setSaveState("saved");
    } catch {
      setSaveState("error");
    } finally {
      setSaving(false);
      if (topics) {
        baselineRef.current = {
          quiet: {
            start: quietStart,
            end: quietEnd,
            timezone,
            enabled: quietEnabled,
          },
          email,
        };
      }
    }
  };

  if (status === "loading") {
    return (
      <Card aria-busy="true" role="status" data-testid="notifications-settings-loading">
        <span className="sr-only">{tc(locale, "notifications.loading")}</span>
        <CardContent className="grid gap-3 pt-6">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-24 w-full" />
        </CardContent>
      </Card>
    );
  }

  if (status === "error" || !topics) {
    return (
      <Card role="alert" data-testid="notifications-settings-error">
        <CardHeader>
          <CardTitle>{tc(locale, "notifications.settings.title")}</CardTitle>
          <CardDescription>{tc(locale, "notifications.settings.loadError")}</CardDescription>
        </CardHeader>
        <CardFooter>
          <Button
            className="min-h-11 sm:min-h-8"
            onClick={() => setReloadToken((token) => token + 1)}
          >
            <RefreshCw aria-hidden />
            {tc(locale, "notifications.retry")}
          </Button>
        </CardFooter>
      </Card>
    );
  }

  return (
    <Card data-testid="notifications-settings">
      <CardHeader>
        <CardTitle>
          <h2 className="text-base font-semibold">{tc(locale, "notifications.settings.title")}</h2>
        </CardTitle>
        <CardDescription>{tc(locale, "notifications.settings.description")}</CardDescription>
      </CardHeader>
      <CardContent className="grid gap-6">
        <div className="grid gap-2" role="group" aria-label={tc(locale, "notifications.settings.topicColumn")}>
          <div className="agent-channel-row text-xs text-muted-foreground">
            <span>{tc(locale, "notifications.settings.topicColumn")}</span>
            <span className="min-w-14 text-center">{tc(locale, "notifications.settings.inApp")}</span>
            <span className="min-w-14 text-center">{tc(locale, "notifications.settings.email")}</span>
          </div>
          {TOPICS.map((topic) => (
            <div
              key={topic}
              className="agent-channel-row border-t py-3"
            >
              <span className="text-sm">{tc(locale, topicLabelKey(topic))}</span>
              <span className="flex min-w-14 justify-center">
                <Switch
                  checked={topics[topic].in_app}
                  aria-label={`${tc(locale, topicLabelKey(topic))} ${tc(locale, "notifications.settings.inApp")}`}
                  onCheckedChange={() => toggleTopic(topic, "in_app")}
                />
              </span>
              <span className="flex min-w-14 justify-center">
                <Switch
                  checked={topics[topic].email}
                  aria-label={`${tc(locale, topicLabelKey(topic))} ${tc(locale, "notifications.settings.email")}`}
                  disabled={!emailConfigured}
                  onCheckedChange={() => toggleTopic(topic, "email")}
                />
              </span>
            </div>
          ))}
        </div>

        <div className="grid gap-1.5">
          <Label htmlFor="notifications-digest">{tc(locale, "notifications.settings.digest")}</Label>
          <Select dir={locale === "he" ? "rtl" : "ltr"}
            value={digest}
            onValueChange={(value) => {
              if (DIGEST_FREQUENCIES.includes(value as DigestFrequency)) {
                changeDigest(value as DigestFrequency);
              }
            }}
          >
            <SelectTrigger
              id="notifications-digest"
              className="w-full min-h-11 sm:min-h-8 sm:w-48"
              aria-label={tc(locale, "notifications.settings.digest")}
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {DIGEST_FREQUENCIES.map((option) => (
                <SelectItem key={option} value={option}>
                  {tc(locale, `notifications.settings.digest.${option}` as LaneKey)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>

        <div className="grid gap-4">
          <div className="flex items-start justify-between gap-4">
            <div className="grid gap-1">
              <h3 className="text-sm font-medium">{tc(locale, "notifications.settings.quietTitle")}</h3>
              <p className="max-w-prose text-xs text-muted-foreground">
                {tc(locale, "notifications.settings.quietDescription")}
              </p>
            </div>
            <Switch
              checked={quietEnabled}
              aria-label={tc(locale, "notifications.settings.quietEnable")}
              onCheckedChange={(checked) => {
                setQuietEnabled(checked);
                setSaveState("idle");
              }}
            />
          </div>
          <div className="grid gap-4 sm:grid-cols-3">
            <div className="grid gap-1.5">
              <Label htmlFor="notifications-quiet-start">{tc(locale, "notifications.settings.quietStart")}</Label>
              <Input
                id="notifications-quiet-start"
                type="time"
                className="min-h-11 sm:min-h-8"
                value={quietStart}
                disabled={!quietEnabled}
                onChange={(event) => {
                  setQuietStart(event.target.value);
                  setSaveState("idle");
                }}
              />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="notifications-quiet-end">{tc(locale, "notifications.settings.quietEnd")}</Label>
              <Input
                id="notifications-quiet-end"
                type="time"
                className="min-h-11 sm:min-h-8"
                value={quietEnd}
                disabled={!quietEnabled}
                onChange={(event) => {
                  setQuietEnd(event.target.value);
                  setSaveState("idle");
                }}
              />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="notifications-timezone">{tc(locale, "notifications.settings.timezone")}</Label>
              <Input
                id="notifications-timezone"
                dir="ltr"
                className="min-h-11 sm:min-h-8"
                value={timezone}
                onChange={(event) => {
                  setTimezone(event.target.value);
                  setSaveState("idle");
                }}
              />
            </div>
          </div>
        </div>

        <div className="grid gap-1.5">
          <Label htmlFor="notifications-email">{tc(locale, "notifications.settings.emailAddress")}</Label>
          <Input
            id="notifications-email"
            dir="ltr"
            type="email"
            inputMode="email"
            className="min-h-11 sm:min-h-8"
            value={email}
            onChange={(event) => {
              setEmail(event.target.value);
              setSaveState("idle");
            }}
          />
          <p className="text-xs text-muted-foreground">
            {tc(locale, "notifications.settings.emailAddressHint")}
          </p>
        </div>

        {emailStatus && !emailStatus.configured ? (
          <p
            className="flex items-start gap-2 rounded-lg border border-dashed p-3 text-sm text-muted-foreground"
            role="status"
            data-testid="notifications-email-unavailable"
          >
            <MailX className="mt-0.5 size-4 shrink-0" aria-hidden />
            {tc(locale, "notifications.settings.emailUnavailable")}
          </p>
        ) : null}

        {autoState === "saving" ? (
          <p className="text-sm text-muted-foreground" role="status" data-testid="notifications-settings-saving">
            {tc(locale, "notifications.settings.saving")}
          </p>
        ) : null}
        {autoState === "error" ? (
          <p className="text-sm text-destructive" role="alert" data-testid="notifications-settings-save-error">
            {tc(locale, "notifications.settings.saveFailed")}
          </p>
        ) : null}
        {autoState === "saved" ? (
          <p className="text-sm" role="status" data-testid="notifications-settings-saved">
            {tc(locale, "notifications.settings.saved")}
          </p>
        ) : null}
        {saveState === "invalidTime" ? (
          <p className="text-sm text-destructive" role="alert" data-testid="notifications-settings-invalid">
            {tc(locale, "notifications.settings.invalidTime")}
          </p>
        ) : null}
      </CardContent>
      <CardFooter>
        <Button
          className="min-h-11 sm:min-h-8"
          disabled={saving}
          onClick={() => void save()}
        >
          <CheckCheck aria-hidden />
          {saving
            ? tc(locale, "notifications.settings.saving")
            : tc(locale, "notifications.settings.save")}
        </Button>
      </CardFooter>
    </Card>
  );
}

/* ------------------------------------------------------------------ inbox */

export default function NotificationsPage({ locale }: { locale: Locale }) {
  const account = useAccount();

  const [status, setStatus] = useState<LoadStatus>("loading");
  const [page, setPage] = useState<NotificationPage | null>(null);
  const [unread, setUnread] = useState(0);
  const [unreadOnly, setUnreadOnly] = useState(false);
  const inboxHeading = useRef<HTMLHeadingElement>(null);
  const [reloadToken, setReloadToken] = useState(0);
  const [moreStatus, setMoreStatus] = useState<"idle" | "loading" | "error">("idle");
  const [notice, setNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"read-all" | "dismiss-all" | null>(null);
  const sseAvailable = useSseAvailable();
  // Capability is the "live" base once hydrated; a failed stream
  // downgrades to polling via the stream effect below (hasStreamFailed),
  // which is a callback update, not an effect-body setState.
  const [hasStreamFailed, setHasStreamFailed] = useState(false);
  const effectiveStreamMode: StreamMode =
    sseAvailable && !hasStreamFailed ? "live" : "polling";
  const pageRef = useRef<NotificationPage | null>(null);

  useEffect(() => {
    pageRef.current = page;
    return () => {
      pageRef.current = null;
    };
  }, [page]);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    fetchJson(`/notifications?limit=${PAGE_LIMIT}`, { signal: controller.signal })
      .then((body) => {
        if (cancelled) {
          return;
        }
        const next = parsePage(body);
        if (!next) {
          setStatus("error");
          return;
        }
        setPage(next);
        setUnread(next.unread);
        setStatus("ready");
      })
      .catch((error: unknown) => {
        if (cancelled || isAbort(error)) {
          return;
        }
        setStatus("error");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [reloadToken]);

  // Live unread badge: SSE when the browser supports it, polling otherwise.
  useEffect(() => {
    if (effectiveStreamMode !== "live") {
      return;
    }
    let closed = false;
    const source = new EventSource(
      `${API_BASE}/notifications/stream?seconds=25&interval=5`,
    );
    const onUnread = (event: MessageEvent) => {
      try {
        const parsed: unknown = JSON.parse(String(event.data));
        const count = parseUnread(parsed);
        if (count !== null) {
          setUnread(count);
        }
      } catch {
        // A malformed frame is ignored; the next real count replaces it.
      }
    };
    source.addEventListener("unread", onUnread as EventListener);
    source.onerror = () => {
      if (!closed) {
        setHasStreamFailed(true);
      }
    };
    return () => {
      closed = true;
      source.removeEventListener("unread", onUnread as EventListener);
      source.close();
    };
  }, [effectiveStreamMode]);

  useEffect(() => {
    if (effectiveStreamMode !== "polling") {
      return;
    }
    let cancelled = false;
    const controller = new AbortController();
    const poll = async () => {
      try {
        const body = await fetchJson("/notifications/unread-count", {
          signal: controller.signal,
        });
        if (!cancelled) {
          const count = parseUnread(body);
          if (count !== null) {
            setUnread(count);
          }
        }
      } catch {
        // The badge keeps its last truthful value on a failed poll.
      }
    };
    void poll();
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") {
        void poll();
      }
    }, POLL_MS);
    return () => {
      cancelled = true;
      controller.abort();
      clearInterval(timer);
    };
  }, [effectiveStreamMode]);

  const loadMore = async () => {
    const current = pageRef.current;
    if (!current?.next_cursor || moreStatus === "loading") {
      return;
    }
    setMoreStatus("loading");
    try {
      const next = parsePage(
        await fetchJson(
          `/notifications?limit=${PAGE_LIMIT}&cursor=${encodeURIComponent(current.next_cursor)}`,
        ),
      );
      if (!next) {
        throw new Error("malformed notifications page");
      }
      setPage((previous) =>
        previous ? { ...next, items: [...previous.items, ...next.items] } : next,
      );
      setUnread(next.unread);
      setMoreStatus("idle");
    } catch {
      setMoreStatus("error");
    }
  };

  const markRead = async (item: Notification) => {
    setActionError(null);
    if (item.read_at) {
      return;
    }
    const previous = pageRef.current;
    const previousUnread = unread;
    // Optimistic mark-read; restored exactly if the server refuses.
    setPage((current) =>
      current
        ? {
            ...current,
            items: current.items.map((entry) =>
              entry.id === item.id
                ? { ...entry, read_at: new Date().toISOString() }
                : entry,
            ),
          }
        : current,
    );
    setUnread(Math.max(0, previousUnread - 1));
    try {
      const body = await fetchJson(`/notifications/${item.id}/read`, { method: "POST" });
      const readAt =
        isRecord(body) && isRecord(body.item) ? optionalString(body.item.read_at) : null;
      const count = isRecord(body) ? parseUnread(body) : null;
      if (readAt) {
        setPage((current) =>
          current
            ? {
                ...current,
                items: current.items.map((entry) =>
                  entry.id === item.id ? { ...entry, read_at: readAt } : entry,
                ),
              }
            : current,
        );
      }
      if (count !== null) {
        setUnread(count);
      }
    } catch {
      if (previous) {
        setPage(previous);
      }
      setUnread(previousUnread);
      setActionError(tc(locale, "notifications.readFailed", { title: item.title }));
    }
  };

  const dismiss = async (item: Notification) => {
    setActionError(null);
    const previous = pageRef.current;
    const previousUnread = unread;
    if (!previous) {
      return;
    }
    // Optimistic removal; restored exactly if the server refuses.
    setPage({
      ...previous,
      items: previous.items.filter((entry) => entry.id !== item.id),
    });
    if (!item.read_at) {
      setUnread(Math.max(0, previousUnread - 1));
    }
    try {
      const body = await fetchJson(`/notifications/${item.id}/dismiss`, { method: "POST" });
      const count = isRecord(body) ? parseUnread(body) : null;
      if (count !== null) {
        setUnread(count);
      }
    } catch {
      setPage(previous);
      setUnread(previousUnread);
      setActionError(tc(locale, "notifications.dismissFailed", { title: item.title }));
    }
  };

  const bulk = async (kind: "read-all" | "dismiss-all") => {
    setBusy(kind);
    setActionError(null);
    setNotice(null);
    try {
      const body = await fetchJson(`/notifications/${kind}`, { method: "POST" });
      const changed = isRecord(body) && typeof body.changed === "number" ? body.changed : 0;
      const count = isRecord(body) ? parseUnread(body) : null;
      if (kind === "read-all") {
        const readAt = new Date().toISOString();
        setPage((previous) =>
          previous
            ? {
                ...previous,
                items: previous.items.map((entry) =>
                  entry.read_at ? entry : { ...entry, read_at: readAt },
                ),
              }
            : previous,
        );
        setNotice(tc(locale, "notifications.markedAll", { changed }));
        setUnread(0);
      } else {
        setPage((previous) => (previous ? { ...previous, items: [] } : previous));
        setNotice(tc(locale, "notifications.dismissedAll", { changed }));
        setUnread(0);
      }
      if (count !== null) {
        setUnread(count);
      }
    } catch {
      setActionError(tc(locale, "notifications.bulkFailed"));
    } finally {
      setBusy(null);
    }
  };

  const badgeLabel =
    unread > 0
      ? tc(locale, "notifications.unreadBadge", { count: unread })
      : tc(locale, "notifications.unreadBadgeNone");
  const hasItems = (page?.items.length ?? 0) > 0;
  const items = page?.items.filter((item) => !unreadOnly || !item.read_at) ?? [];
  const copy = inboxCopy[locale];

  // Keep keyboard users in the list when an optimistic update removes a row.
  const focusAfterRemoval = (node: HTMLElement) => {
    const row = node.closest("li");
    const neighbor = row?.nextElementSibling ?? row?.previousElementSibling;
    (neighbor?.querySelector<HTMLElement>("button") ?? inboxHeading.current)?.focus();
  };

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={dashboardHref(locale, "/notifications")}
    >
      <div className="agent-surface" data-testid="notifications-page">
        <header className="grid gap-2">
          <div className="flex flex-wrap items-center gap-3">
            <h1 ref={inboxHeading} tabIndex={-1} className="text-2xl font-semibold tracking-tight">
              <Bell className="me-2 inline size-5" aria-hidden />
              {tc(locale, "notifications.title")}
            </h1>
            <Badge
              variant={unread > 0 ? "default" : "secondary"}
              data-testid="notification-unread-badge"
              aria-live="polite"
            >
              {badgeLabel}
            </Badge>
            <span className="text-xs text-muted-foreground" data-testid="notifications-stream-mode">
              {effectiveStreamMode === "live"
                ? tc(locale, "notifications.stream.live")
                : tc(locale, "notifications.stream.polling")}
            </span>
            <Button asChild variant="ghost" className="ms-auto">
              <a href="#delivery-settings"><SlidersHorizontal aria-hidden />{copy.delivery}</a>
            </Button>
          </div>
        </header>

        {notice ? (
          <p className="text-sm" role="status" data-testid="notifications-notice">
            {notice}
          </p>
        ) : null}
        {actionError ? (
          <p className="flex items-center gap-1.5 text-sm text-destructive" role="alert" data-testid="notifications-action-error">
            <CircleAlert className="size-4" aria-hidden />
            {actionError}
          </p>
        ) : null}

        {status === "loading" ? (
          <div className="grid gap-3" role="status" aria-busy="true">
            <span className="sr-only">{tc(locale, "notifications.loading")}</span>
            <Skeleton className="h-24 w-full" />
            <Skeleton className="h-24 w-full" />
          </div>
        ) : null}

        {status === "error" ? (
          <SidebarError
            title={tc(locale, "notifications.error")}
            body={tc(locale, "notifications.error")}
            retryLabel={tc(locale, "notifications.retry")}
            onRetry={() => setReloadToken((token) => token + 1)}
            testId="notifications-error"
          />
        ) : null}

        {status === "ready" && page ? (
          <Card>
            <CardContent className="grid gap-4">
              {hasItems ? (
                <div className="agent-notification-actions">
                  <Button
                    variant={unreadOnly ? "secondary" : "outline"}
                    aria-pressed={unreadOnly}
                    onClick={() => setUnreadOnly((value) => !value)}
                  >
                    <MailOpen aria-hidden />
                    {copy.unreadOnly}
                  </Button>
                  <Button
                    variant="ghost"
                    className="min-h-11 sm:min-h-8"
                    disabled={busy !== null || unread === 0}
                    onClick={() => void bulk("read-all")}
                  >
                    <CheckCheck aria-hidden />
                    {tc(locale, "notifications.markAllRead")}
                  </Button>
                  {!unreadOnly ? (
                    <Button
                      variant="ghost"
                      className="min-h-11 sm:min-h-8"
                      disabled={busy !== null}
                      onClick={() => void bulk("dismiss-all")}
                    >
                      <Trash2 aria-hidden />
                      {tc(locale, "notifications.dismissAll")}
                    </Button>
                  ) : null}
                </div>
              ) : null}

              {!hasItems ? (
                <EmptyState
                  icon={BellOff}
                  title={tc(locale, "notifications.emptyTitle")}
                  description={tc(locale, "notifications.emptyBody")}
                />
              ) : items.length === 0 ? (
                <p role="status" className="text-sm text-muted-foreground">{copy.noUnreadLoaded}</p>
              ) : (
                <ul className="agent-inbox" data-testid="notification-list">
                  {items.map((item) => (
                    <li
                      key={item.id}
                      className="agent-message"
                      tabIndex={-1}
                      data-testid="notification-item"
                      data-unread={item.read_at ? "false" : "true"}
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        {!item.read_at ? (
                          <span
                            className="size-2 rounded-full bg-primary"
                            aria-label={tc(locale, "notifications.unread")}
                          />
                        ) : null}
                        {item.read_at ? (
                          <span className="text-sm"><bdi>{item.title}</bdi></span>
                        ) : (
                          <Button
                            variant="ghost"
                            type="button"
                            disabled={busy !== null}
                            className="h-auto min-h-11 max-w-full justify-start whitespace-normal px-1 text-start font-semibold hover:underline"
                            aria-label={tc(locale, "notifications.markReadLabel", { title: item.title })}
                            onClick={(event) => {
                              if (unreadOnly) focusAfterRemoval(event.currentTarget);
                              else event.currentTarget.closest("li")?.focus();
                              void markRead(item);
                            }}
                          >
                            <bdi>{item.title}</bdi>
                          </Button>
                        )}
                        <Badge variant="outline">{tc(locale, topicLabelKey(item.topic))}</Badge>
                        {item.delivery_state === "deferred_quiet_hours" ? (
                          <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
                            <Clock className="size-3" aria-hidden />
                            {tc(locale, "notifications.deferred", {
                              date: dateLabel(locale, item.deliver_after),
                            })}
                          </span>
                        ) : null}
                      </div>
                      {item.body ? <p className="text-sm text-muted-foreground">{item.body}</p> : null}
                      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-muted-foreground">
                        <time dateTime={item.created_at}>{dateLabel(locale, item.created_at)}</time>
                        {item.read_at ? (
                          <span>
                            {tc(locale, "notifications.readAt", {
                              date: dateLabel(locale, item.read_at),
                            })}
                          </span>
                        ) : null}
                        {item.link ? (
                          <a
                            href={item.link}
                            className="underline underline-offset-2"
                            target="_blank"
                            rel={linkRel(item.link)}
                          >
                            {item.link}
                          </a>
                        ) : null}
                      </div>
                      <div className="agent-message-action">
                        <Button
                          variant="ghost"
                          className="min-h-11 sm:min-h-8"
                          aria-label={tc(locale, "notifications.dismissLabel", { title: item.title })}
                          disabled={busy !== null}
                          onClick={(event) => {
                            focusAfterRemoval(event.currentTarget);
                            void dismiss(item);
                          }}
                        >
                          <Trash2 aria-hidden />
                          {tc(locale, "notifications.dismiss")}
                        </Button>
                      </div>
                    </li>
                  ))}
                </ul>
              )}

              {page.next_cursor ? (
                <div className="flex flex-col items-start gap-2">
                  <Button
                    variant="outline"
                    className="min-h-11 sm:min-h-8"
                    disabled={moreStatus === "loading"}
                    onClick={() => void loadMore()}
                  >
                    {moreStatus === "loading"
                      ? tc(locale, "notifications.loadingMore")
                      : tc(locale, "notifications.loadMore")}
                  </Button>
                  {moreStatus === "error" ? (
                    <p className="text-sm text-destructive" role="alert">
                      {tc(locale, "notifications.loadMoreError")}
                    </p>
                  ) : null}
                </div>
              ) : null}
            </CardContent>
          </Card>
        ) : null}

        <section id="delivery-settings" tabIndex={-1} aria-label={copy.delivery}>
          <PreferencesSection locale={locale} />
        </section>
      </div>
    </AppShell>
  );
}

export { TOPICS as NOTIFICATION_TOPICS };
