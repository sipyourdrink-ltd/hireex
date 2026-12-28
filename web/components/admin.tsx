"use client";

import { NativeSelect } from "@/components/ui/native-select";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  BriefcaseBusiness,
  ChevronLeft,
  ChevronRight,
  Ellipsis,
  ListChecks,
  Monitor,
  Trash2,
  UserCheck,
  UserMinus,
  CircleAlert,
  Database,
  Flag,
  Mail,
  RefreshCw,
  Search,
  ShieldAlert,
  Users,
} from "lucide-react";

import { AlertDialog } from "radix-ui";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import laneCopy from "@/messages/lanes/admin.json";

import { AppShell } from "@/components/app-shell";
import { Badge } from "@/components/ui/badge";
import { jobsCopy } from "@/lib/job-controls-copy";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDate, localePath, type Locale, type MessageValues } from "@/i18n";
import { useAccount } from "@/lib/account";
import { API_BASE } from "@/lib/api-base";
import { SourceCredit } from "@/components/source-credit";

const PAGE_SIZE = 20;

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

class ApiError extends Error {
  readonly status: number;
  readonly detail: string | null;

  constructor(status: number, detail: string | null) {
    super(detail ?? `request failed with ${status}`);
    this.status = status;
    this.detail = detail;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function str(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function num(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function isDenied(error: unknown): error is ApiError {
  return error instanceof ApiError && (error.status === 401 || error.status === 403);
}

// Keep an unresponsive write from trapping focus in a confirmation dialog.
// A timeout signals an unknown outcome, never permission to replay the write.
function confirmedWrite(path: string, body?: string) {
  return fetchJson(path, { method: "POST", body, signal: AbortSignal.timeout(30_000) });
}

function timedOut(error: unknown) {
  return isRecord(error) && error.name === "TimeoutError";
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
  init.signal?.throwIfAborted();
  if (!response.ok) {
    const detail = isRecord(body) ? str(body.detail) : null;
    throw new ApiError(response.status, detail);
  }
  return body;
}

function queryString(params: Record<string, string | number | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined || value === "" || value === "all") continue;
    search.set(key, String(value));
  }
  const serialized = search.toString();
  return serialized ? `?${serialized}` : "";
}

/** Wrapped so render-time expiry display does not call ``Date.now`` inline. */
function nowMs(): number {
  return Date.now();
}

function dateLabel(locale: Locale, iso: string | null): string {
  if (!iso) return tc(locale, "admin.common.none");
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return tc(locale, "admin.common.none");
  return formatDate(locale, parsed, { dateStyle: "medium", timeStyle: "short" });
}

/* --------------------------------------------------------------- payloads */

type AdminUser = {
  id: string;
  email: string | null;
  role: string;
  status: string;
  is_owner: boolean;
  created_at: string;
  deactivated_at: string | null;
  deleted_at: string | null;
  active_sessions: number;
};

type SessionView = {
  id: string;
  user_id: string;
  created_at: string;
  expires_at: string;
  revoked_at: string | null;
};

type PageData<T> = {
  items: T[];
  total: number;
  page: number;
  page_size: number;
};

type Invitation = {
  id: string;
  email: string;
  role: string;
  created_at: string;
  expires_at: string;
  accepted_at: string | null;
  revoked_at: string | null;
};

type InvitationResult = { invitation: Invitation; token: string; accept_path: string };

type Job = { id: string; title: string; company: string; source: string; url: string; collected_at: string };

type Run = {
  id: string;
  user_id: string;
  user_email: string | null;
  status: string;
  stop_actor: string | null;
  stop_reason: string | null;
  created_at: string;
  stopped_at: string | null;
};

type AuditEntry = {
  id: number;
  actor_user_id: string | null;
  action: string;
  target_user_id: string | null;
  detail: Record<string, unknown>;
  created_at: string;
};

type Monitoring = {
  checked_at: string;
  database_ok: boolean;
  users_total: number;
  users_active: number;
  active_sessions: number;
  open_discovery_runs: number;
  jobs_total: number;
  last_audit_at: string | null;
  redis: Record<string, unknown>;
};

function parseUser(value: unknown): AdminUser | null {
  if (!isRecord(value) || typeof value.id !== "string") return null;
  return {
    id: value.id,
    email: str(value.email),
    role: str(value.role) ?? "member",
    status: str(value.status) ?? "unknown",
    is_owner: value.is_owner === true,
    created_at: str(value.created_at) ?? "",
    deactivated_at: str(value.deactivated_at),
    deleted_at: str(value.deleted_at),
    active_sessions: num(value.active_sessions),
  };
}

function parseSession(value: unknown): SessionView | null {
  if (
    !isRecord(value) ||
    typeof value.id !== "string" ||
    typeof value.user_id !== "string" ||
    typeof value.created_at !== "string" ||
    typeof value.expires_at !== "string"
  ) {
    return null;
  }
  return {
    id: value.id,
    user_id: value.user_id,
    created_at: value.created_at,
    expires_at: value.expires_at,
    revoked_at: str(value.revoked_at),
  };
}

function parsePage<T>(
  value: unknown,
  parseItem: (item: unknown) => T | null,
): PageData<T> | null {
  if (!isRecord(value) || !Array.isArray(value.items)) return null;
  const items = value.items
    .map(parseItem)
    .filter((item): item is T => item !== null);
  return {
    items,
    total: num(value.total),
    page: Math.max(1, num(value.page) || 1),
    page_size: Math.max(1, num(value.page_size) || PAGE_SIZE),
  };
}

function parseInvitation(value: unknown): Invitation | null {
  if (
    !isRecord(value) ||
    typeof value.id !== "string" ||
    typeof value.email !== "string" ||
    typeof value.expires_at !== "string"
  ) {
    return null;
  }
  return {
    id: value.id,
    email: value.email,
    role: str(value.role) ?? "member",
    created_at: str(value.created_at) ?? "",
    expires_at: value.expires_at,
    accepted_at: str(value.accepted_at),
    revoked_at: str(value.revoked_at),
  };
}

function parseInvitationResult(value: unknown): InvitationResult | null {
  if (!isRecord(value)) return null;
  const invitation = parseInvitation(value.invitation);
  const token = str(value.token);
  const acceptPath = str(value.accept_path);
  if (!invitation || !token || !acceptPath) return null;
  return { invitation, token, accept_path: acceptPath };
}

function parseJob(value: unknown): Job | null {
  if (
    !isRecord(value) ||
    typeof value.id !== "string" ||
    typeof value.title !== "string" ||
    typeof value.company !== "string"
  ) {
    return null;
  }
  return {
    id: value.id,
    title: value.title,
    company: value.company,
    source: str(value.source) ?? "",
    url: str(value.url) ?? "",
    collected_at: str(value.collected_at) ?? "",
  };
}

function parseRun(value: unknown): Run | null {
  if (
    !isRecord(value) ||
    typeof value.id !== "string" ||
    typeof value.user_id !== "string" ||
    typeof value.status !== "string"
  ) {
    return null;
  }
  return {
    id: value.id,
    user_id: value.user_id,
    user_email: str(value.user_email),
    status: value.status,
    stop_actor: str(value.stop_actor),
    stop_reason: str(value.stop_reason),
    created_at: str(value.created_at) ?? "",
    stopped_at: str(value.stopped_at),
  };
}

function parseAuditEntry(value: unknown): AuditEntry | null {
  if (!isRecord(value) || typeof value.id !== "number" || typeof value.action !== "string") {
    return null;
  }
  return {
    id: value.id,
    actor_user_id: str(value.actor_user_id),
    action: value.action,
    target_user_id: str(value.target_user_id),
    detail: isRecord(value.detail) ? value.detail : {},
    created_at: str(value.created_at) ?? "",
  };
}

function parseSessionList(value: unknown): SessionView[] | null {
  if (!Array.isArray(value)) return null;
  return value.map(parseSession).filter((item): item is SessionView => item !== null);
}

function parseMonitoring(value: unknown): Monitoring | null {
  if (!isRecord(value) || typeof value.database_ok !== "boolean") return null;
  return {
    checked_at: str(value.checked_at) ?? "",
    database_ok: value.database_ok,
    users_total: num(value.users_total),
    users_active: num(value.users_active),
    active_sessions: num(value.active_sessions),
    open_discovery_runs: num(value.open_discovery_runs),
    jobs_total: num(value.jobs_total),
    last_audit_at: str(value.last_audit_at),
    redis: isRecord(value.redis) ? value.redis : {},
  };
}

/* ------------------------------------------------------------------ views */

function ErrorNote({ children }: { children: React.ReactNode }) {
  return (
    <div
      role="alert"
      className="flex items-start gap-2 rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-sm"
    >
      <CircleAlert aria-hidden className="mt-0.5 size-4 text-destructive" />
      <span>{children}</span>
    </div>
  );
}

function SectionError({
  locale,
  message,
  onRetry,
}: {
  locale: Locale;
  message?: string;
  onRetry: () => void;
}) {
  return (
    <div className="grid gap-3" data-testid="admin-section-error">
      <ErrorNote>{message ?? tc(locale, "admin.common.loadError")}</ErrorNote>
      <div>
        <Button type="button" variant="outline" onClick={onRetry}>
          {tc(locale, "admin.common.retry")}
        </Button>
      </div>
    </div>
  );
}

function Pager<T>({
  locale,
  data,
  onPage,
}: {
  locale: Locale;
  data: PageData<T>;
  onPage: (page: number) => void;
}) {
  const pages = Math.max(1, Math.ceil(data.total / data.page_size));
  const from = data.total === 0 ? 0 : (data.page - 1) * data.page_size + 1;
  const to = Math.min(data.total, data.page * data.page_size);
  return (
    <div
      className="flex flex-wrap items-center justify-between gap-3 text-sm"
      data-testid="admin-pager"
    >
      <span className="text-muted-foreground">
        {tc(locale, "admin.pager.range", { from, to, total: data.total })}
      </span>
      <div className="flex items-center gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={data.page <= 1}
          onClick={() => onPage(data.page - 1)}
        >
          <ChevronLeft aria-hidden className="rtl:rotate-180" /> {tc(locale, "admin.pager.prev")}
        </Button>
        <span className="text-xs text-muted-foreground">
          {tc(locale, "admin.pager.page", { page: data.page, pages })}
        </span>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={data.page >= pages}
          onClick={() => onPage(data.page + 1)}
        >
          {tc(locale, "admin.pager.next")} <ChevronRight aria-hidden className="rtl:rotate-180" />
        </Button>
      </div>
    </div>
  );
}

function ConfirmPanel({
  children,
  confirmDisabled = false,
  testId = "admin-confirm",
  returnFocus,
  fallbackFocus,
  title,
  body,
  note,
  confirmLabel,
  cancelLabel,
  workingLabel,
  working,
  error,
  onConfirm,
  onCancel,
}: {
  title: string;
  body: string;
  note?: string | null;
  children?: React.ReactNode;
  confirmDisabled?: boolean;
  testId?: string;
  returnFocus: { current: HTMLButtonElement | null };
  fallbackFocus?: { current: HTMLButtonElement | null };
  confirmLabel: string;
  cancelLabel: string;
  workingLabel: string;
  working: boolean;
  error: string | null;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <AlertDialog.Root open onOpenChange={(open) => { if (!open && !working) onCancel(); }}>
      <AlertDialog.Portal>
        <AlertDialog.Overlay className="fixed inset-0 z-50 bg-black/40" />
        <AlertDialog.Content
          data-slot="dialog-content"
          data-testid={testId}
          onCloseAutoFocus={(event) => {
            const origin = returnFocus.current;
            const target = origin?.isConnected && !origin.disabled
              ? origin
              : fallbackFocus?.current ?? document.querySelector<HTMLElement>("#main-content [role=tab][aria-selected=true]");
            if (target) {
              event.preventDefault();
              target.focus();
            }
          }}
          className="fixed start-1/2 top-1/2 z-50 grid w-[min(26rem,calc(100%-2rem))] -translate-x-1/2 -translate-y-1/2 gap-3 rounded-xl bg-popover p-5 text-sm text-popover-foreground shadow-lg rtl:translate-x-1/2"
        >
          <AlertDialog.Title className="text-base font-semibold">{title}</AlertDialog.Title>
          <AlertDialog.Description className="wrap-anywhere">{body}</AlertDialog.Description>
          {note ? <p className="text-muted-foreground">{note}</p> : null}
          {children}
          {error ? <p role="alert" className="text-destructive">{error}</p> : null}
          <div className="mt-2 flex flex-wrap justify-end gap-2">
            <AlertDialog.Cancel asChild>
              <Button type="button" variant="outline" disabled={working}>{cancelLabel}</Button>
            </AlertDialog.Cancel>
            <Button type="button" variant="destructive" disabled={working || confirmDisabled} aria-busy={working} onClick={onConfirm}>
              {working ? workingLabel : confirmLabel}
            </Button>
          </div>
        </AlertDialog.Content>
      </AlertDialog.Portal>
    </AlertDialog.Root>
  );
}

/* -------------------------------------------------------------- monitoring */

function MonitoringPanel({
  locale,
  monitoring,
  loading,
  onRefresh,
}: {
  locale: Locale;
  monitoring: Monitoring;
  loading: boolean;
  onRefresh: () => void;
}) {
  const redisConfigured =
    monitoring.redis.configured === true
      ? true
      : monitoring.redis.configured === false
        ? false
        : null;
  const probes = [
    {
      id: "database",
      label: tc(locale, "admin.monitoring.database"),
      ok: monitoring.database_ok,
      detail: monitoring.database_ok
        ? tc(locale, "admin.monitoring.databaseOk")
        : tc(locale, "admin.monitoring.databaseFail"),
      probed: true,
      icon: Database,
    },
    {
      id: "redis",
      label: tc(locale, "admin.monitoring.redis"),
      ok: null,
      detail: [
        redisConfigured === true
          ? tc(locale, "admin.monitoring.redisConfigured")
          : redisConfigured === false
            ? tc(locale, "admin.monitoring.redisUnconfigured")
            : tc(locale, "admin.common.none"),
        tc(locale, "admin.monitoring.redisNotProbed"),
      ].join(" · "),
      probed: false,
      icon: Activity,
    },
  ];
  const counters: { key: LaneKey; value: number | string; id: string }[] = [
    { key: "admin.monitoring.usersTotal", value: monitoring.users_total, id: "users-total" },
    { key: "admin.monitoring.usersActive", value: monitoring.users_active, id: "users-active" },
    {
      key: "admin.monitoring.activeSessions",
      value: monitoring.active_sessions,
      id: "active-sessions",
    },
    {
      key: "admin.monitoring.openRuns",
      value: monitoring.open_discovery_runs,
      id: "open-runs",
    },
    { key: "admin.monitoring.jobsTotal", value: monitoring.jobs_total, id: "jobs-total" },
    {
      key: "admin.monitoring.lastAudit",
      value: monitoring.last_audit_at
        ? dateLabel(locale, monitoring.last_audit_at)
        : tc(locale, "admin.monitoring.none"),
      id: "last-audit",
    },
  ];
  return (
    <Card data-testid="admin-monitoring">
      <CardHeader>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <CardTitle>{tc(locale, "admin.monitoring.title")}</CardTitle>
            <CardDescription>{tc(locale, "admin.monitoring.description")}</CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <span className="text-xs text-muted-foreground">
              {tc(locale, "admin.monitoring.checkedAt", {
                when: dateLabel(locale, monitoring.checked_at),
              })}
            </span>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={onRefresh}
              disabled={loading}
            >
              <RefreshCw aria-hidden className="size-4" />
              {tc(locale, "admin.refresh")}
            </Button>
          </div>
        </div>
      </CardHeader>
      <CardContent className="grid gap-4">
        <ul className="grid gap-3 sm:grid-cols-2">
          {probes.map((probe) => {
            const Icon = probe.icon;
            return (
              <li
                key={probe.id}
                data-testid={`admin-probe-${probe.id}`}
                className="flex items-start gap-3 rounded-xl border bg-card p-4"
              >
                <span className="mt-0.5 text-muted-foreground">
                  <Icon aria-hidden className="size-4" />
                </span>
                <div className="grid gap-1">
                  <span className="text-sm font-medium">{probe.label}</span>
                  <span className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                    <Badge
                      variant={
                        probe.ok === true
                          ? "default"
                          : probe.ok === false
                            ? "destructive"
                            : "outline"
                      }
                    >
                      {probe.probed
                        ? probe.ok
                          ? tc(locale, "admin.monitoring.badgeOk")
                          : tc(locale, "admin.monitoring.badgeFail")
                        : tc(locale, "admin.monitoring.badgeNotProbed")}
                    </Badge>
                    <span>{probe.detail}</span>
                  </span>
                </div>
              </li>
            );
          })}
        </ul>
        <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3">
          {counters.map((counter) => (
            <div
              key={counter.id}
              data-testid={`admin-count-${counter.id}`}
              className="rounded-xl border bg-card p-3"
            >
              <dt className="text-xs text-muted-foreground">{tc(locale, counter.key)}</dt>
              <dd className="text-lg font-semibold">{counter.value}</dd>
            </div>
          ))}
        </dl>
      </CardContent>
    </Card>
  );
}

/* ------------------------------------------------------------------ users */

type StateAction = "activate" | "deactivate" | "delete" | "restore" | "purge";

const STATE_TARGET: Record<StateAction, string> = {
  activate: "active",
  deactivate: "deactivated",
  delete: "deleted",
  restore: "restored",
  purge: "deleted",
};

function actionsFor(user: AdminUser): StateAction[] {
  if (user.is_owner) return [];
  if (user.status === "deleted") return ["restore", "purge"];
  if (user.status === "deactivated") return ["activate", "delete"];
  return ["deactivate", "delete"];
}

function roleLabel(locale: Locale, role: string) {
  if (role === "owner") return tc(locale, "admin.users.detailOwner");
  if (role === "member" || role === "admin") return tc(locale, `admin.invitations.role.${role}`);
  return role;
}

function statusLabel(locale: Locale, status: string) {
  if (status === "active" || status === "deactivated" || status === "deleted") {
    return tc(locale, `admin.users.status.${status}`);
  }
  return status;
}

function statusVariant(status: string): "default" | "secondary" | "destructive" | "outline" {
  if (status === "active") return "default";
  if (status === "deleted") return "destructive";
  return "secondary";
}

function UserSessions({
  locale,
  sessions,
  onRevoke,
  busyId,
}: {
  locale: Locale;
  sessions: SessionView[];
  onRevoke: (session: SessionView) => void;
  busyId: string | null;
}) {
  if (sessions.length === 0) {
    return (
      <p className="text-sm text-muted-foreground">
        {tc(locale, "admin.users.detailNoSessions")}
      </p>
    );
  }
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>{tc(locale, "admin.sessions.col.id")}</TableHead>
          <TableHead>{tc(locale, "admin.sessions.col.created")}</TableHead>
          <TableHead>{tc(locale, "admin.sessions.col.expires")}</TableHead>
          <TableHead>{tc(locale, "admin.sessions.col.state")}</TableHead>
          <TableHead className="text-end">{tc(locale, "admin.users.col.actions")}</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {sessions.map((session) => {
          const expired = new Date(session.expires_at).getTime() < nowMs();
          const state = session.revoked_at
            ? tc(locale, "admin.sessions.state.revoked")
            : expired
              ? tc(locale, "admin.sessions.state.expired")
              : tc(locale, "admin.sessions.state.active");
          return (
            <TableRow key={session.id} data-testid={`admin-session-${session.id}`}>
              <TableCell mobileLabel={tc(locale, "admin.sessions.col.id")} className="font-mono text-xs">{session.id.slice(0, 8)}</TableCell>
              <TableCell mobileLabel={tc(locale, "admin.sessions.col.created")}>{dateLabel(locale, session.created_at)}</TableCell>
              <TableCell mobileLabel={tc(locale, "admin.sessions.col.expires")}>{dateLabel(locale, session.expires_at)}</TableCell>
              <TableCell mobileLabel={tc(locale, "admin.sessions.col.state")}>
                <Badge variant={session.revoked_at ? "secondary" : expired ? "outline" : "default"}>
                  {state}
                </Badge>
              </TableCell>
              <TableCell mobileLabel={tc(locale, "admin.users.col.actions")} className="text-end">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={session.revoked_at !== null || busyId === session.id}
                  onClick={() => onRevoke(session)}
                >
                  {tc(locale, "admin.sessions.revoke")}
                </Button>
              </TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}

function UsersPanel({
  locale,
  onDenied,
  onChanged,
}: {
  locale: Locale;
  onDenied: () => void;
  onChanged: () => void;
}) {
  const [searchDraft, setSearchDraft] = useState("");
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("all");
  const [page, setPage] = useState(1);
  const [data, setData] = useState<PageData<AdminUser> | null>(null);
  const [loadState, setLoadState] = useState<"loading" | "ready" | "error">("loading");
  const [reloadToken, setReloadToken] = useState(0);
  const [detail, setDetail] = useState<{
    userId: string;
    user: AdminUser | null;
    sessions: SessionView[];
    state: "loading" | "ready" | "error";
  } | null>(null);
  const actionOrigin = useRef<HTMLButtonElement | null>(null);
  const [pending, setPending] = useState<{ user: AdminUser; action: StateAction } | null>(null);
  const [applying, setApplying] = useState(false);
  const [applyError, setApplyError] = useState<string | null>(null);
  const [sessionBusy, setSessionBusy] = useState<string | null>(null);
  const [sessionError, setSessionError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    let cancelled = false;
    fetchJson(
      `/admin/users${queryString({ search, status, page, page_size: PAGE_SIZE })}`,
      { signal: controller.signal },
    )
      .then((body) => {
        const parsed = parsePage(body, parseUser);
        if (!parsed) throw new Error("malformed user page");
        if (cancelled) return;
        setData(parsed);
        setLoadState("ready");
      })
      .catch((error: unknown) => {
        if (cancelled || controller.signal.aborted) return;
        if (isDenied(error)) {
          onDenied();
          return;
        }
        setLoadState("error");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [search, status, page, reloadToken, onDenied]);

  const openDetail = useCallback(
    async (user: AdminUser) => {
      setSessionError(null);
      setDetail({ userId: user.id, user, sessions: [], state: "loading" });
      try {
        const body = await fetchJson(`/admin/users/${user.id}`);
        if (!isRecord(body)) throw new Error("malformed user detail");
        const parsedUser = parseUser(body);
        const sessions = parseSessionList(body.sessions) ?? [];
        setDetail({ userId: user.id, user: parsedUser, sessions, state: "ready" });
      } catch (error) {
        if (isDenied(error)) {
          onDenied();
          return;
        }
        setDetail((previous) => (previous ? { ...previous, state: "error" } : previous));
      }
    },
    [onDenied],
  );

  const applyState = useCallback(async () => {
    if (!pending) return;
    setApplying(true);
    setApplyError(null);
    try {
      if (pending.action === "purge") {
        await confirmedWrite(`/admin/users/${pending.user.id}/purge`);
      } else {
        await confirmedWrite(`/admin/users/${pending.user.id}/state`, JSON.stringify({ state: STATE_TARGET[pending.action] }));
      }
      setPending(null);
      setReloadToken((token) => token + 1);
      if (detail?.userId === pending.user.id) {
        void openDetail(pending.user);
      }
      onChanged();
    } catch (error) {
      if (isDenied(error)) {
        onDenied();
        return;
      }
      if (timedOut(error)) {
        setPending(null);
        setApplyError(tc(locale, "admin.confirm.unknown"));
        setReloadToken((token) => token + 1);
        return;
      }
      setApplyError(
        tc(locale, "admin.confirm.failed", {
          detail:
            error instanceof ApiError && error.detail
              ? error.detail
              : tc(locale, "admin.common.error"),
        }),
      );
    } finally {
      setApplying(false);
    }
  }, [pending, detail, openDetail, onChanged, onDenied, locale]);

  const revokeSession = useCallback(
    async (session: SessionView) => {
      setSessionBusy(session.id);
      setSessionError(null);
      try {
        await fetchJson(`/admin/sessions/${session.id}/revoke`, { method: "POST" });
        setDetail((previous) =>
          previous
            ? {
                ...previous,
                sessions: previous.sessions.map((item) =>
                  item.id === session.id ? { ...item, revoked_at: new Date().toISOString() } : item,
                ),
              }
            : previous,
        );
        setReloadToken((token) => token + 1);
      } catch (error) {
        if (isDenied(error)) {
          onDenied();
          return;
        }
        setSessionError(tc(locale, "admin.sessions.revokeFailed"));
      } finally {
        setSessionBusy(null);
      }
    },
    [locale, onDenied],
  );

  const openAction = (user: AdminUser, action: StateAction) => {
    setApplyError(null);
    setPending({ user, action });
  };

  return (
    <Card data-testid="admin-users">
      <CardHeader>
        <CardTitle>{tc(locale, "admin.users.title")}</CardTitle>
        <CardDescription>{tc(locale, "admin.users.description")}</CardDescription>
        {!pending && applyError ? <ErrorNote>{applyError}</ErrorNote> : null}
      </CardHeader>
      <CardContent className="grid gap-4">
        <form
          className="flex flex-wrap items-end gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            setPage(1);
            setSearch(searchDraft.trim());
          }}
        >
          <div className="grid gap-1">
            <Label htmlFor="admin-users-search">{tc(locale, "admin.users.searchLabel")}</Label>
            <Input
              id="admin-users-search"
              value={searchDraft}
              placeholder={tc(locale, "admin.users.searchPlaceholder")}
              onChange={(event) => setSearchDraft(event.target.value)}
            />
          </div>
          <div className="grid gap-1">
            <Label htmlFor="admin-users-status">{tc(locale, "admin.users.statusLabel")}</Label>
            <NativeSelect
              id="admin-users-status"
              data-testid="admin-users-status"
              className="min-h-11 rounded-lg border border-input bg-background px-2 text-sm"
              value={status}
              onChange={(event) => {
                setPage(1);
                setStatus(event.target.value);
              }}
            >
              <option value="all">{tc(locale, "admin.users.status.all")}</option>
              <option value="active">{tc(locale, "admin.users.status.active")}</option>
              <option value="deactivated">{tc(locale, "admin.users.status.deactivated")}</option>
              <option value="deleted">{tc(locale, "admin.users.status.deleted")}</option>
            </NativeSelect>
          </div>
          <Button type="submit" variant="outline">
            <Search aria-hidden className="size-4" />
            {tc(locale, "admin.users.search")}
          </Button>
        </form>

        {loadState === "error" && !data ? (
          <SectionError
            locale={locale}
            message={tc(locale, "admin.users.loadError")}
            onRetry={() => setReloadToken((token) => token + 1)}
          />
        ) : null}

        {data && loadState === "ready" ? (
          data.items.length === 0 ? (
            <EmptyState
              icon={Users}
              title={tc(locale, "admin.users.empty")}
              description={tc(locale, "admin.users.emptyBody")}
            />
          ) : (
            <div className="grid gap-4">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{tc(locale, "admin.users.col.email")}</TableHead>
                    <TableHead>{tc(locale, "admin.users.col.role")}</TableHead>
                    <TableHead>{tc(locale, "admin.users.col.status")}</TableHead>
                    <TableHead>{tc(locale, "admin.users.col.sessions")}</TableHead>
                    <TableHead>{tc(locale, "admin.users.col.created")}</TableHead>
                    <TableHead className="text-end">
                      {tc(locale, "admin.users.col.actions")}
                    </TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {data.items.map((user) => {
                    const isOpen = detail?.userId === user.id;
                    return (
                      <UserRow
                        key={user.id}
                        locale={locale}
                        user={user}
                        isOpen={isOpen}
                        onToggle={() =>
                          isOpen ? setDetail(null) : void openDetail(user)
                        }
                        onAction={(action, trigger) => {
                          actionOrigin.current = trigger;
                          openAction(user, action);
                        }}
                      />
                    );
                  })}
                </TableBody>
              </Table>
              <Pager locale={locale} data={data} onPage={setPage} />

              {pending ? (
                <ConfirmPanel
                  returnFocus={actionOrigin}
                  title={tc(locale, "admin.confirm.title")}
                  body={tc(locale, "admin.confirm.body", {
                    email: pending.user.email ?? pending.user.id,
                    state: tc(locale, `admin.state.${pending.action}`),
                  })}
                  note={
                    pending.action === "delete"
                      ? tc(locale, "admin.confirm.note.delete")
                      : pending.action === "purge"
                        ? tc(locale, "admin.confirm.note.purge")
                        : null
                  }
                  confirmLabel={tc(locale, "admin.confirm.confirm")}
                  cancelLabel={tc(locale, "admin.confirm.cancel")}
                  workingLabel={tc(locale, "admin.confirm.working")}
                  working={applying}
                  error={applyError}
                  onConfirm={() => void applyState()}
                  onCancel={() => {
                    setPending(null);
                    setApplyError(null);
                  }}
                />
              ) : null}

              {detail ? (
                <div
                  className="grid gap-3 rounded-xl border bg-muted/30 p-4"
                  data-testid="admin-user-detail"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div>
                      <p className="text-sm font-medium">
                        {tc(locale, "admin.users.detailTitle")} ·{" "}
                        {detail.user?.email ?? detail.userId}
                      </p>
                      {detail.user?.deactivated_at ? (
                        <p className="text-xs text-muted-foreground">
                          {tc(locale, "admin.users.detailDeactivated", {
                            when: dateLabel(locale, detail.user.deactivated_at),
                          })}
                        </p>
                      ) : null}
                      {detail.user?.deleted_at ? (
                        <p className="text-xs text-muted-foreground">
                          {tc(locale, "admin.users.detailDeleted", {
                            when: dateLabel(locale, detail.user.deleted_at),
                          })}
                        </p>
                      ) : null}
                    </div>
                    <Button type="button" variant="ghost" size="sm" onClick={() => setDetail(null)}>
                      {tc(locale, "admin.users.detailClose")}
                    </Button>
                  </div>
                  <p className="text-sm font-medium">
                    {tc(locale, "admin.users.detailSessions")}
                  </p>
                  {sessionError ? <ErrorNote>{sessionError}</ErrorNote> : null}
                  {detail.state === "loading" ? (
                    <Skeleton className="h-24 w-full" />
                  ) : detail.state === "error" ? (
                    <ErrorNote>{tc(locale, "admin.users.loadError")}</ErrorNote>
                  ) : (
                    <UserSessions
                      locale={locale}
                      sessions={detail.sessions}
                      onRevoke={(session) => void revokeSession(session)}
                      busyId={sessionBusy}
                    />
                  )}
                </div>
              ) : null}
            </div>
          )
        ) : (
          <Skeleton className="h-48 w-full" aria-label={tc(locale, "admin.loading")} />
        )}
      </CardContent>
    </Card>
  );
}

function UserRow({
  locale,
  user,
  isOpen,
  onToggle,
  onAction,
}: {
  locale: Locale;
  user: AdminUser;
  isOpen: boolean;
  onToggle: () => void;
  onAction: (action: StateAction, trigger: HTMLButtonElement | null) => void;
}) {
  const actions = actionsFor(user);
  const trigger = useRef<HTMLButtonElement>(null);
  return (
    <TableRow data-testid={`admin-user-${user.id}`}>
      <TableCell mobileLabel={tc(locale, "admin.users.col.email")} className="font-medium">
        {user.email ?? tc(locale, "admin.common.none")}
        {user.is_owner ? (
          <Badge variant="outline" className="ms-2">
            {tc(locale, "admin.users.detailOwner")}
          </Badge>
        ) : null}
      </TableCell>
      <TableCell mobileLabel={tc(locale, "admin.users.col.role")}>{roleLabel(locale, user.role)}</TableCell>
      <TableCell mobileLabel={tc(locale, "admin.users.col.status")}>
        <Badge variant={statusVariant(user.status)}>{statusLabel(locale, user.status)}</Badge>
      </TableCell>
      <TableCell mobileLabel={tc(locale, "admin.users.col.sessions")}>{user.active_sessions}</TableCell>
      <TableCell mobileLabel={tc(locale, "admin.users.col.created")}>{dateLabel(locale, user.created_at)}</TableCell>
      <TableCell mobileLabel={tc(locale, "admin.users.col.actions")} className="text-end">
        <div className="flex flex-wrap justify-end gap-1.5">
          <Button type="button" variant="ghost" size="sm" aria-expanded={isOpen} onClick={onToggle}>
            {isOpen ? tc(locale, "admin.users.hide") : tc(locale, "admin.users.view")}
          </Button>
          {actions.length > 0 && (
            <DropdownMenu dir={locale === "he" ? "rtl" : "ltr"} modal={false}>
              <DropdownMenuTrigger asChild>
                <Button
                  ref={trigger}
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  aria-label={`${tc(locale, "admin.users.col.actions")} · ${user.email ?? user.id}`}
                >
                  <Ellipsis aria-hidden />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                {actions.map((action) => {
                  const destructive = action === "delete" || action === "purge";
                  const Icon = destructive ? Trash2 : action === "deactivate" ? UserMinus : UserCheck;
                  return (
                    <DropdownMenuItem
                      key={action}
                      variant={destructive ? "destructive" : "default"}
                      onSelect={() => {
                        onAction(action, trigger.current);
                      }}
                    >
                      <Icon aria-hidden /> {tc(locale, `admin.state.${action}`)}
                    </DropdownMenuItem>
                  );
                })}
              </DropdownMenuContent>
            </DropdownMenu>
          )}
        </div>
      </TableCell>
    </TableRow>
  );
}

/* --------------------------------------------------------------- sessions */

function SessionsPanel({ locale, onDenied }: { locale: Locale; onDenied: () => void }) {
  const [searchDraft, setSearchDraft] = useState("");
  const [results, setResults] = useState<AdminUser[] | null>(null);
  const [selected, setSelected] = useState<AdminUser | null>(null);
  const [sessions, setSessions] = useState<SessionView[]>([]);
  const [loadState, setLoadState] = useState<"idle" | "loading" | "ready" | "error">("idle");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const revokeOrigin = useRef<HTMLButtonElement | null>(null);
  const clearOrigin = useRef<HTMLButtonElement | null>(null);
  const [confirmAll, setConfirmAll] = useState(false);
  const [revokingAll, setRevokingAll] = useState(false);

  const findUsers = useCallback(
    async (event: React.FormEvent) => {
      event.preventDefault();
      const term = searchDraft.trim();
      try {
        const body = await fetchJson(
          `/admin/users${queryString({ search: term, page: 1, page_size: 10 })}`,
        );
        const parsed = parsePage(body, parseUser);
        if (!parsed) throw new Error("malformed user page");
        setResults(parsed.items);
      } catch (failure) {
        if (isDenied(failure)) {
          onDenied();
          return;
        }
        setError(tc(locale, "admin.users.loadError"));
      }
    },
    [searchDraft, locale, onDenied],
  );

  const loadSessions = useCallback(
    async (user: AdminUser) => {
      setSelected(user);
      setConfirmAll(false);
      setNotice(null);
      setError(null);
      setLoadState("loading");
      try {
        const body = await fetchJson(`/admin/users/${user.id}/sessions`);
        const parsed = parseSessionList(body);
        if (!parsed) throw new Error("malformed sessions");
        setSessions(parsed);
        setLoadState("ready");
      } catch (failure) {
        if (isDenied(failure)) {
          onDenied();
          return;
        }
        setLoadState("error");
      }
    },
    [onDenied],
  );

  const revoke = useCallback(
    async (session: SessionView) => {
      setBusyId(session.id);
      setError(null);
      try {
        await fetchJson(`/admin/sessions/${session.id}/revoke`, { method: "POST" });
        setSessions((previous) =>
          previous.map((item) =>
            item.id === session.id ? { ...item, revoked_at: new Date().toISOString() } : item,
          ),
        );
      } catch (failure) {
        if (isDenied(failure)) {
          onDenied();
          return;
        }
        setError(tc(locale, "admin.sessions.revokeFailed"));
      } finally {
        setBusyId(null);
      }
    },
    [locale, onDenied],
  );

  const revokeAll = useCallback(async () => {
    if (!selected) return;
    setRevokingAll(true);
    setError(null);
    try {
      const body = await confirmedWrite(`/admin/users/${selected.id}/sessions/revoke`);
      const count = isRecord(body) ? num(body.revoked) : 0;
      setConfirmAll(false);
      await loadSessions(selected);
      setNotice(tc(locale, "admin.sessions.revokeAllDone", { count }));
    } catch (failure) {
      if (isDenied(failure)) {
        onDenied();
        return;
      }
      if (timedOut(failure)) {
        void loadSessions(selected);
        setError(tc(locale, "admin.confirm.unknown"));
        return;
      }
      setError(tc(locale, "admin.sessions.revokeFailed"));
    } finally {
      setRevokingAll(false);
    }
  }, [selected, loadSessions, locale, onDenied]);

  return (
    <Card data-testid="admin-sessions">
      <CardHeader>
        <CardTitle>{tc(locale, "admin.sessions.title")}</CardTitle>
        <CardDescription>{tc(locale, "admin.sessions.description")}</CardDescription>
      </CardHeader>
      <CardContent className="grid gap-4">
        <form className="flex flex-wrap items-end gap-3" onSubmit={(event) => void findUsers(event)}>
          <div className="grid gap-1">
            <Label htmlFor="admin-sessions-search">{tc(locale, "admin.users.searchLabel")}</Label>
            <Input
              id="admin-sessions-search"
              value={searchDraft}
              placeholder={tc(locale, "admin.sessions.searchPlaceholder")}
              onChange={(event) => setSearchDraft(event.target.value)}
            />
          </div>
          <Button type="submit" variant="outline">
            <Search aria-hidden className="size-4" />
            {tc(locale, "admin.users.search")}
          </Button>
        </form>

        {results ? (
          results.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              {tc(locale, "admin.users.empty")}
            </p>
          ) : (
            <ul className="flex flex-wrap gap-2" data-testid="admin-session-users">
              {results.map((user) => (
                <li key={user.id}>
                  <Button
                    type="button"
                    variant={selected?.id === user.id ? "default" : "outline"}
                    size="sm"
                    onClick={() => void loadSessions(user)}
                  >
                    {user.email ?? user.id}
                  </Button>
                </li>
              ))}
            </ul>
          )
        ) : null}

        {!selected ? (
          <p className="text-sm text-muted-foreground">{tc(locale, "admin.sessions.pick")}</p>
        ) : (
          <div className="grid gap-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-sm font-medium">
                {tc(locale, "admin.sessions.selected", {
                  email: selected.email ?? selected.id,
                })}
              </p>
              <div className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={revokingAll || sessions.every((item) => item.revoked_at !== null)}
                  ref={revokeOrigin}
                  onClick={() => {
                    setError(null);
                    setConfirmAll(true);
                  }}
                >
                  {tc(locale, "admin.sessions.revokeAll")}
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  ref={clearOrigin}
                  onClick={() => {
                    setSelected(null);
                    setSessions([]);
                    setResults(null);
                    setNotice(null);
                  }}
                >
                  {tc(locale, "admin.sessions.clear")}
                </Button>
              </div>
            </div>

            {notice ? (
              <p role="status" className="text-sm text-muted-foreground">
                {notice}
              </p>
            ) : null}
            {error && !confirmAll ? <ErrorNote>{error}</ErrorNote> : null}

            {confirmAll ? (
              <ConfirmPanel
                returnFocus={revokeOrigin}
                fallbackFocus={clearOrigin}
                title={tc(locale, "admin.sessions.revokeAll")}
                body={tc(locale, "admin.sessions.selected", {
                  email: selected.email ?? selected.id,
                })}
                confirmLabel={tc(locale, "admin.confirm.confirm")}
                cancelLabel={tc(locale, "admin.confirm.cancel")}
                workingLabel={tc(locale, "admin.confirm.working")}
                working={revokingAll}
                error={error}
                onConfirm={() => void revokeAll()}
                onCancel={() => setConfirmAll(false)}
              />
            ) : null}

            {loadState === "loading" ? (
              <Skeleton className="h-32 w-full" />
            ) : loadState === "error" ? (
              <SectionError
                locale={locale}
                message={tc(locale, "admin.sessions.loadError")}
                onRetry={() => void loadSessions(selected)}
              />
            ) : sessions.length === 0 ? (
              <EmptyState
                icon={ShieldAlert}
                title={tc(locale, "admin.sessions.empty")}
                description={tc(locale, "admin.sessions.description")}
              />
            ) : (
              <UserSessions
                locale={locale}
                sessions={sessions}
                onRevoke={(session) => void revoke(session)}
                busyId={busyId}
              />
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}

/* ------------------------------------------------------------ invitations */

function invitationStatus(locale: Locale, invitation: Invitation): LaneKey {
  if (invitation.accepted_at) return "admin.invitations.status.accepted";
  if (invitation.revoked_at) return "admin.invitations.status.revoked";
  if (new Date(invitation.expires_at).getTime() < nowMs()) {
    return "admin.invitations.status.expired";
  }
  return "admin.invitations.status.pending";
}

function InvitationsPanel({ locale, onDenied }: { locale: Locale; onDenied: () => void }) {
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("member");
  const [creating, setCreating] = useState(false);
  const [result, setResult] = useState<InvitationResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [invitations, setInvitations] = useState<Invitation[] | null>(null);
  const [listError, setListError] = useState(false);
  const [reloadToken, setReloadToken] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let cancelled = false;
    fetchJson("/admin/invitations", { signal: controller.signal })
      .then((body) => {
        if (!Array.isArray(body)) throw new Error("malformed invitations");
        if (cancelled) return;
        setInvitations(
          body.map(parseInvitation).filter((item): item is Invitation => item !== null),
        );
        setListError(false);
      })
      .catch((failure: unknown) => {
        if (cancelled || controller.signal.aborted) return;
        if (isDenied(failure)) {
          onDenied();
          return;
        }
        setListError(true);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [reloadToken, onDenied]);

  const create = useCallback(
    async (event: React.FormEvent) => {
      event.preventDefault();
      setCreating(true);
      setError(null);
      setResult(null);
      try {
        const body = await fetchJson("/admin/invitations", {
          method: "POST",
          body: JSON.stringify({ email: email.trim(), role }),
        });
        const parsed = parseInvitationResult(body);
        if (!parsed) throw new Error("malformed invitation result");
        setResult(parsed);
        setEmail("");
        setReloadToken((token) => token + 1);
      } catch (failure) {
        if (isDenied(failure)) {
          onDenied();
          return;
        }
        setError(
          tc(locale, "admin.invitations.createFailed", {
            detail:
              failure instanceof ApiError && failure.detail
                ? failure.detail
                : tc(locale, "admin.common.error"),
          }),
        );
      } finally {
        setCreating(false);
      }
    },
    [email, role, locale, onDenied],
  );

  return (
    <div className="grid gap-4">
      <Card data-testid="admin-invitations">
        <CardHeader>
          <CardTitle>{tc(locale, "admin.invitations.title")}</CardTitle>
          <CardDescription>{tc(locale, "admin.invitations.description")}</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-4">
          <form className="flex flex-wrap items-end gap-3" onSubmit={(event) => void create(event)}>
            <div className="grid min-w-56 flex-1 gap-1">
              <Label htmlFor="admin-invitation-email">{tc(locale, "admin.invitations.email")}</Label>
              <Input
                id="admin-invitation-email"
                type="email"
                required
                value={email}
                onChange={(event) => setEmail(event.target.value)}
              />
            </div>
            <div className="grid gap-1">
              <Label htmlFor="admin-invitation-role">{tc(locale, "admin.invitations.role")}</Label>
              <NativeSelect
                id="admin-invitation-role"
                data-testid="admin-invitation-role"
                className="min-h-11 rounded-lg border border-input bg-background px-2 text-sm"
                value={role}
                onChange={(event) => setRole(event.target.value)}
              >
                <option value="member">{tc(locale, "admin.invitations.role.member")}</option>
                <option value="admin">{tc(locale, "admin.invitations.role.admin")}</option>
              </NativeSelect>
            </div>
            <Button type="submit" disabled={creating} aria-busy={creating}>
              <Mail aria-hidden className="size-4" />
              {creating
                ? tc(locale, "admin.invitations.creating")
                : tc(locale, "admin.invitations.create")}
            </Button>
          </form>

          {error ? <ErrorNote>{error}</ErrorNote> : null}

          {result ? (
            <div
              className="grid gap-2 rounded-xl border bg-muted/40 p-4 text-sm"
              data-testid="admin-invitation-result"
            >
              <p className="font-medium">
                {tc(locale, "admin.invitations.created", { email: result.invitation.email })}
              </p>
              <div className="grid gap-1">
                <span className="text-xs text-muted-foreground">
                  {tc(locale, "admin.invitations.token")}
                </span>
                <code
                  className="break-all rounded bg-background p-2 font-mono text-xs"
                  data-testid="admin-invitation-token"
                >
                  {result.token}
                </code>
              </div>
              <div className="grid gap-1">
                <span className="text-xs text-muted-foreground">
                  {tc(locale, "admin.invitations.acceptPath")}
                </span>
                <code className="break-all font-mono text-xs">{result.accept_path}</code>
              </div>
              <p className="text-muted-foreground">{tc(locale, "admin.invitations.tokenOnce")}</p>
              <div>
                <Button type="button" variant="outline" size="sm" onClick={() => setResult(null)}>
                  {tc(locale, "admin.invitations.dismiss")}
                </Button>
              </div>
            </div>
          ) : null}

          <div className="grid gap-2">
            <p className="text-sm font-medium">{tc(locale, "admin.invitations.listTitle")}</p>
            {listError ? (
              <SectionError
                locale={locale}
                onRetry={() => setReloadToken((token) => token + 1)}
              />
            ) : invitations === null ? (
              <Skeleton className="h-24 w-full" />
            ) : invitations.length === 0 ? (
              <EmptyState
                icon={Mail}
                title={tc(locale, "admin.invitations.empty")}
                description={tc(locale, "admin.invitations.description")}
              />
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{tc(locale, "admin.invitations.col.email")}</TableHead>
                    <TableHead>{tc(locale, "admin.invitations.col.role")}</TableHead>
                    <TableHead>{tc(locale, "admin.invitations.col.created")}</TableHead>
                    <TableHead>{tc(locale, "admin.invitations.col.expires")}</TableHead>
                    <TableHead>{tc(locale, "admin.invitations.col.status")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {invitations.map((invitation) => (
                    <TableRow key={invitation.id} data-testid={`admin-invitation-${invitation.id}`}>
                      <TableCell mobileLabel={tc(locale, "admin.invitations.col.email")}>{invitation.email}</TableCell>
                      <TableCell mobileLabel={tc(locale, "admin.invitations.col.role")}>{roleLabel(locale, invitation.role)}</TableCell>
                      <TableCell mobileLabel={tc(locale, "admin.invitations.col.created")}>{dateLabel(locale, invitation.created_at)}</TableCell>
                      <TableCell mobileLabel={tc(locale, "admin.invitations.col.expires")}>{dateLabel(locale, invitation.expires_at)}</TableCell>
                      <TableCell mobileLabel={tc(locale, "admin.invitations.col.status")}>
                        <Badge variant="outline">{tc(locale, invitationStatus(locale, invitation))}</Badge>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

/* ------------------------------------------------------- jobs & discovery */

const RUN_STATUSES = ["queued", "running", "completed", "failed", "stopped_by_user"] as const;

function isOpenRun(run: Run): boolean {
  return run.status === "queued" || run.status === "running";
}

function JobsPanel({ locale, onDenied }: { locale: Locale; onDenied: () => void }) {
  const [searchDraft, setSearchDraft] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [jobs, setJobs] = useState<PageData<Job> | null>(null);
  const [loadState, setLoadState] = useState<"loading" | "ready" | "error">("loading");
  const [reloadToken, setReloadToken] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let cancelled = false;
    fetchJson(
      `/admin/jobs${queryString({ search, page, page_size: PAGE_SIZE })}`,
      { signal: controller.signal },
    )
      .then((body) => {
        const parsed = parsePage(body, parseJob);
        if (!parsed) throw new Error("malformed jobs");
        if (cancelled) return;
        setJobs(parsed);
        setLoadState("ready");
      })
      .catch((failure: unknown) => {
        if (cancelled || controller.signal.aborted) return;
        if (isDenied(failure)) {
          onDenied();
          return;
        }
        setLoadState("error");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [search, page, reloadToken, onDenied]);

  return (
    <Card data-testid="admin-jobs">
      <CardHeader>
        <CardTitle>{tc(locale, "admin.jobs.title")}</CardTitle>
        <CardDescription>{tc(locale, "admin.jobs.description")}</CardDescription>
      </CardHeader>
      <CardContent className="grid gap-4">
        <form
          className="flex flex-wrap items-end gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            setPage(1);
            setSearch(searchDraft.trim());
          }}
        >
          <div className="grid gap-1">
            <Label htmlFor="admin-jobs-search">{tc(locale, "admin.users.searchLabel")}</Label>
            <Input
              id="admin-jobs-search"
              value={searchDraft}
              placeholder={tc(locale, "admin.jobs.searchPlaceholder")}
              onChange={(event) => setSearchDraft(event.target.value)}
            />
          </div>
          <Button type="submit" variant="outline">
            <Search aria-hidden className="size-4" />
            {tc(locale, "admin.users.search")}
          </Button>
        </form>

        {loadState === "error" && !jobs ? (
          <SectionError
            locale={locale}
            onRetry={() => setReloadToken((token) => token + 1)}
          />
        ) : jobs && loadState === "ready" ? (
          jobs.items.length === 0 ? (
            <EmptyState
              icon={Search}
              title={tc(locale, "admin.jobs.empty")}
              description={tc(locale, "admin.jobs.description")}
            />
          ) : (
            <>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{tc(locale, "admin.jobs.col.title")}</TableHead>
                    <TableHead>{tc(locale, "admin.jobs.col.company")}</TableHead>
                    <TableHead>{tc(locale, "admin.jobs.col.source")}</TableHead>
                    <TableHead>{tc(locale, "admin.jobs.col.collected")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {jobs.items.map((job) => (
                    <TableRow key={job.id}>
                      <TableCell mobileLabel={tc(locale, "admin.jobs.col.title")} className="font-medium">{job.title}</TableCell>
                      <TableCell mobileLabel={tc(locale, "admin.jobs.col.company")}>{job.company}</TableCell>
                      <TableCell mobileLabel={tc(locale, "admin.jobs.col.source")}><SourceCredit source={job.source} url={job.url} /></TableCell>
                      <TableCell mobileLabel={tc(locale, "admin.jobs.col.collected")}>{dateLabel(locale, job.collected_at)}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
              <Pager locale={locale} data={jobs} onPage={setPage} />
            </>
          )
        ) : (
          <Skeleton className="h-40 w-full" />
        )}
      </CardContent>
    </Card>
  );
}

function DiscoveryPanel({ locale, onDenied }: { locale: Locale; onDenied: () => void }) {
  const [status, setStatus] = useState("all");
  const [page, setPage] = useState(1);
  const [runs, setRuns] = useState<PageData<Run> | null>(null);
  const [loadState, setLoadState] = useState<"loading" | "ready" | "error">("loading");
  const [reloadToken, setReloadToken] = useState(0);
  const stopOrigin = useRef<HTMLButtonElement | null>(null);
  const [stopping, setStopping] = useState<Run | null>(null);
  const [reason, setReason] = useState("");
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    let cancelled = false;
    fetchJson(
      `/admin/discovery/runs${queryString({ status, page, page_size: PAGE_SIZE })}`,
      { signal: controller.signal },
    )
      .then((body) => {
        const parsed = parsePage(body, parseRun);
        if (!parsed) throw new Error("malformed runs");
        if (cancelled) return;
        setRuns(parsed);
        setLoadState("ready");
      })
      .catch((failure: unknown) => {
        if (cancelled || controller.signal.aborted) return;
        if (isDenied(failure)) {
          onDenied();
          return;
        }
        setLoadState("error");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [status, page, reloadToken, onDenied]);

  const stopRun = useCallback(async () => {
    if (!stopping) return;
    const cleaned = reason.trim();
    if (!cleaned) return;
    setWorking(true);
    setError(null);
    try {
      await confirmedWrite(`/admin/discovery/runs/${stopping.id}/stop`, JSON.stringify({ reason: cleaned }));
      setStopping(null);
      setReason("");
      setReloadToken((token) => token + 1);
    } catch (failure) {
      if (isDenied(failure)) {
        onDenied();
        return;
      }
      if (timedOut(failure)) {
        setStopping(null);
        setError(tc(locale, "admin.confirm.unknown"));
        setReloadToken((token) => token + 1);
        return;
      }
      setError(
        tc(locale, "admin.discovery.stopFailed", {
          detail:
            failure instanceof ApiError && failure.detail
              ? failure.detail
              : tc(locale, "admin.common.error"),
        }),
      );
    } finally {
      setWorking(false);
    }
  }, [stopping, reason, locale, onDenied]);

  return (
    <Card data-testid="admin-discovery">
      <CardHeader>
        <CardTitle>{tc(locale, "admin.discovery.title")}</CardTitle>
        <CardDescription>{tc(locale, "admin.discovery.description")}</CardDescription>
        {!stopping && error ? <ErrorNote>{error}</ErrorNote> : null}
      </CardHeader>
      <CardContent className="grid gap-4">
        <div className="flex flex-wrap items-end gap-3">
          <div className="grid gap-1">
            <Label htmlFor="admin-run-status">{tc(locale, "admin.discovery.statusLabel")}</Label>
            <NativeSelect
              id="admin-run-status"
              data-testid="admin-run-status"
              className="min-h-11 rounded-lg border border-input bg-background px-2 text-sm"
              value={status}
              onChange={(event) => {
                setPage(1);
                setStatus(event.target.value);
              }}
            >
              <option value="all">{tc(locale, "admin.discovery.status.all")}</option>
              {RUN_STATUSES.map((value) => (
                <option key={value} value={value}>
                  {jobsCopy(locale)[value]}
                </option>
              ))}
            </NativeSelect>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => setReloadToken((token) => token + 1)}
          >
            <RefreshCw aria-hidden className="size-4" />
            {tc(locale, "admin.refresh")}
          </Button>
        </div>

        {loadState === "error" && !runs ? (
          <SectionError
            locale={locale}
            onRetry={() => setReloadToken((token) => token + 1)}
          />
        ) : runs && loadState === "ready" ? (
          runs.items.length === 0 ? (
            <EmptyState
              icon={Activity}
              title={tc(locale, "admin.discovery.empty")}
              description={tc(locale, "admin.discovery.description")}
            />
          ) : (
            <>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{tc(locale, "admin.discovery.col.user")}</TableHead>
                    <TableHead>{tc(locale, "admin.discovery.col.status")}</TableHead>
                    <TableHead>{tc(locale, "admin.discovery.col.created")}</TableHead>
                    <TableHead>{tc(locale, "admin.discovery.col.stopped")}</TableHead>
                    <TableHead className="text-end">
                      {tc(locale, "admin.users.col.actions")}
                    </TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {runs.items.map((run) => (
                    <TableRow key={run.id} data-testid={`admin-run-${run.id}`}>
                      <TableCell mobileLabel={tc(locale, "admin.discovery.col.user")}>{run.user_email ?? run.user_id.slice(0, 8)}</TableCell>
                      <TableCell mobileLabel={tc(locale, "admin.discovery.col.status")}>
                        <Badge
                          variant={
                            run.status === "failed"
                              ? "destructive"
                              : isOpenRun(run)
                                ? "default"
                                : "secondary"
                          }
                        >
                          {RUN_STATUSES.find((value) => value === run.status)
                            ? jobsCopy(locale)[run.status as (typeof RUN_STATUSES)[number]] : run.status}
                        </Badge>
                      </TableCell>
                      <TableCell mobileLabel={tc(locale, "admin.discovery.col.created")}>{dateLabel(locale, run.created_at)}</TableCell>
                      <TableCell mobileLabel={tc(locale, "admin.discovery.col.stopped")}>
                        {run.stopped_at
                          ? tc(locale, "admin.discovery.stopped", {
                              actor: run.stop_actor ?? tc(locale, "admin.common.none"),
                              reason: run.stop_reason ?? tc(locale, "admin.common.none"),
                            })
                          : tc(locale, "admin.common.none")}
                      </TableCell>
                      <TableCell mobileLabel={tc(locale, "admin.users.col.actions")} className="text-end">
                        {isOpenRun(run) ? (
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={(event) => {
                              stopOrigin.current = event.currentTarget;
                              setStopping(run);
                              setReason("");
                              setError(null);
                            }}
                          >
                            <Flag aria-hidden className="size-4" />
                            {tc(locale, "admin.discovery.stop")}
                          </Button>
                        ) : null}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
              <Pager locale={locale} data={runs} onPage={setPage} />
            </>
          )
        ) : (
          <Skeleton className="h-40 w-full" />
        )}

        {stopping ? (
          <ConfirmPanel
            returnFocus={stopOrigin}
            testId="admin-stop-confirm"
            title={tc(locale, "admin.discovery.stopTitle")}
            body={tc(locale, "admin.discovery.stopBody", { email: stopping.user_email ?? stopping.user_id })}
            confirmLabel={tc(locale, "admin.discovery.stopConfirm")}
            cancelLabel={tc(locale, "admin.discovery.stopCancel")}
            workingLabel={tc(locale, "admin.confirm.working")}
            working={working}
            confirmDisabled={!reason.trim()}
            error={error}
            onConfirm={() => void stopRun()}
            onCancel={() => { setError(null); setStopping(null); }}
          >
            <div className="grid gap-1">
              <Label htmlFor="admin-stop-reason">{tc(locale, "admin.discovery.stopReason")}</Label>
              <Input
                id="admin-stop-reason"
                maxLength={500}
                value={reason}
                disabled={working}
                onChange={(event) => setReason(event.target.value)}
              />
            </div>
          </ConfirmPanel>
        ) : null}
      </CardContent>
    </Card>
  );
}

/* ------------------------------------------------------------------ audit */

function AuditPanel({ locale, onDenied }: { locale: Locale; onDenied: () => void }) {
  const [entries, setEntries] = useState<AuditEntry[] | null>(null);
  const [loadState, setLoadState] = useState<"loading" | "ready" | "error">("loading");
  const [reloadToken, setReloadToken] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let cancelled = false;
    fetchJson("/admin/audit?limit=100", { signal: controller.signal })
      .then((body) => {
        if (!Array.isArray(body)) throw new Error("malformed audit");
        if (cancelled) return;
        setEntries(
          body.map(parseAuditEntry).filter((item): item is AuditEntry => item !== null),
        );
        setLoadState("ready");
      })
      .catch((failure: unknown) => {
        if (cancelled || controller.signal.aborted) return;
        if (isDenied(failure)) {
          onDenied();
          return;
        }
        setLoadState("error");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [reloadToken, onDenied]);

  return (
    <Card data-testid="admin-audit">
      <CardHeader>
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <CardTitle>{tc(locale, "admin.audit.title")}</CardTitle>
            <CardDescription>{tc(locale, "admin.audit.description")}</CardDescription>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => setReloadToken((token) => token + 1)}
          >
            <RefreshCw aria-hidden className="size-4" />
            {tc(locale, "admin.refresh")}
          </Button>
        </div>
      </CardHeader>
      <CardContent>
        {loadState === "error" && entries === null ? (
          <SectionError
            locale={locale}
            onRetry={() => setReloadToken((token) => token + 1)}
          />
        ) : entries === null ? (
          <Skeleton className="h-40 w-full" />
        ) : entries.length === 0 ? (
          <EmptyState
            icon={Flag}
            title={tc(locale, "admin.audit.empty")}
            description={tc(locale, "admin.audit.description")}
          />
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{tc(locale, "admin.audit.col.when")}</TableHead>
                <TableHead>{tc(locale, "admin.audit.col.actor")}</TableHead>
                <TableHead>{tc(locale, "admin.audit.col.action")}</TableHead>
                <TableHead>{tc(locale, "admin.audit.col.target")}</TableHead>
                <TableHead>{tc(locale, "admin.audit.col.detail")}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {entries.map((entry) => (
                <TableRow key={entry.id} data-testid={`admin-audit-${entry.id}`}>
                  <TableCell mobileLabel={tc(locale, "admin.audit.col.when")}>{dateLabel(locale, entry.created_at)}</TableCell>
                  <TableCell mobileLabel={tc(locale, "admin.audit.col.actor")} className="font-mono text-xs">
                    {entry.actor_user_id?.slice(0, 8) ?? tc(locale, "admin.common.none")}
                  </TableCell>
                  <TableCell mobileLabel={tc(locale, "admin.audit.col.action")} className="font-medium">{entry.action}</TableCell>
                  <TableCell mobileLabel={tc(locale, "admin.audit.col.target")} className="font-mono text-xs">
                    {entry.target_user_id?.slice(0, 8) ?? tc(locale, "admin.common.none")}
                  </TableCell>
                  <TableCell mobileLabel={tc(locale, "admin.audit.col.detail")} className="max-w-72 whitespace-normal text-xs">
                    {Object.keys(entry.detail).length > 0 ? (
                      <details className="hx-disclosure">
                        <summary>{tc(locale, "admin.audit.col.detail")}</summary>
                        <pre dir="ltr" className="max-h-64 overflow-auto whitespace-pre-wrap break-all rounded-md bg-muted p-2 text-start">
                          {JSON.stringify(entry.detail, null, 2)}
                        </pre>
                      </details>
                    ) : tc(locale, "admin.common.none")}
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

/* ------------------------------------------------------------------ shell */

type Section = "monitoring" | "users" | "sessions" | "invitations" | "jobs" | "audit";

const SECTIONS: readonly { id: Section; key: LaneKey; icon: typeof Activity }[] = [
  { id: "monitoring", key: "admin.tabs.monitoring", icon: Activity },
  { id: "users", key: "admin.tabs.users", icon: Users },
  { id: "sessions", key: "admin.tabs.sessions", icon: Monitor },
  { id: "invitations", key: "admin.tabs.invitations", icon: Mail },
  { id: "jobs", key: "admin.tabs.jobs", icon: BriefcaseBusiness },
  { id: "audit", key: "admin.tabs.audit", icon: ListChecks },
];

export function AdminPage({ locale }: { locale: Locale }) {
  const account = useAccount();
  const [access, setAccess] = useState<"loading" | "ready" | "denied" | "error">("loading");
  const [deniedStatus, setDeniedStatus] = useState<number | null>(null);
  const [monitoring, setMonitoring] = useState<Monitoring | null>(null);
  const [monitoringLoading, setMonitoringLoading] = useState(true);
  const [reloadToken, setReloadToken] = useState(0);
  const [section, setSection] = useState<Section>("monitoring");
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    let cancelled = false;
    fetchJson("/admin/monitoring", { signal: controller.signal })
      .then((body) => {
        const parsed = parseMonitoring(body);
        if (!parsed) throw new Error("malformed monitoring");
        if (cancelled) return;
        setMonitoring(parsed);
        setAccess("ready");
      })
      .catch((error: unknown) => {
        if (cancelled || controller.signal.aborted) return;
        if (isDenied(error)) {
          setDeniedStatus(error.status);
          setAccess("denied");
          return;
        }
        setAccess("error");
      })
      .finally(() => {
        if (!cancelled) setMonitoringLoading(false);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [reloadToken]);

  const onDenied = useCallback(() => {
    setDeniedStatus(403);
    setAccess("denied");
  }, []);

  const refreshMonitoring = useCallback(() => {
    setAccess((previous) => (previous === "error" ? "loading" : previous));
    setMonitoringLoading(true);
    setReloadToken((token) => token + 1);
  }, []);

  if (access === "denied") {
    return (
      <main
        className="mx-auto grid w-full max-w-xl gap-4 px-4 py-16"
        data-testid="admin-denied"
      >
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <ShieldAlert aria-hidden className="size-5 text-destructive" />
              {tc(locale, "admin.denied.title")}
            </CardTitle>
            <CardDescription>{tc(locale, "admin.denied.body")}</CardDescription>
          </CardHeader>
          <CardContent className="grid gap-3">
            <p className="text-xs text-muted-foreground" data-testid="admin-denied-status">
              {tc(locale, "admin.denied.status", { status: deniedStatus ?? 403 })}
            </p>
            <div>
              <Button asChild variant="outline">
                <a href={localePath(locale, "/jobs")}>{tc(locale, "admin.denied.home")}</a>
              </Button>
            </div>
          </CardContent>
        </Card>
      </main>
    );
  }

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, "/admin")}
    >
      <div className="hx-admin grid w-full max-w-6xl gap-6" data-testid="admin-page">
        <header className="grid gap-2">
          <h1 className="text-2xl font-semibold tracking-tight">{tc(locale, "admin.title")}</h1>
          <p className="max-w-prose text-sm text-muted-foreground">{tc(locale, "admin.lede")}</p>
        </header>

        {access === "loading" ? (
          <Skeleton className="h-72 w-full" aria-label={tc(locale, "admin.loading")} />
        ) : access === "error" ? (
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <CircleAlert aria-hidden className="size-4 text-destructive" />
                {tc(locale, "admin.loadErrorTitle")}
              </CardTitle>
              <CardDescription>{tc(locale, "admin.loadErrorBody")}</CardDescription>
            </CardHeader>
            <CardContent>
              <Button type="button" onClick={refreshMonitoring}>
                {tc(locale, "admin.retry")}
              </Button>
            </CardContent>
          </Card>
        ) : (
          <Tabs
            value={section}
            activationMode="manual"
            dir={locale === "he" ? "rtl" : "ltr"}
            onValueChange={(value) => {
              const next = SECTIONS.find((item) => item.id === value);
              if (next) setSection(next.id);
            }}
          >
            <TabsList
              aria-label={tc(locale, "admin.title")}
              className="h-auto w-full flex-wrap justify-start gap-1"
              variant="line"
              data-testid="admin-tabs"
            >
              {SECTIONS.map((item) => (
                <TabsTrigger
                  key={item.id}
                  value={item.id}
                  className="h-auto min-h-11 min-w-0 whitespace-normal px-3"
                >
                  <item.icon aria-hidden />
                  {tc(locale, item.key)}
                </TabsTrigger>
              ))}
            </TabsList>
            <TabsContent value={section}>

            {section === "monitoring" ? (
              monitoring ? (
                <MonitoringPanel
                  locale={locale}
                  monitoring={monitoring}
                  loading={monitoringLoading}
                  onRefresh={refreshMonitoring}
                />
              ) : (
                <Skeleton className="h-64 w-full" />
              )
            ) : null}
            {section === "users" ? (
              <UsersPanel locale={locale} onDenied={onDenied} onChanged={refreshMonitoring} />
            ) : null}
            {section === "sessions" ? (
              <SessionsPanel locale={locale} onDenied={onDenied} />
            ) : null}
            {section === "invitations" ? (
              <InvitationsPanel locale={locale} onDenied={onDenied} />
            ) : null}
            {section === "jobs" ? (
              <div className="grid gap-4">
                <JobsPanel locale={locale} onDenied={onDenied} />
                <DiscoveryPanel locale={locale} onDenied={onDenied} />
              </div>
            ) : null}
            {section === "audit" ? <AuditPanel locale={locale} onDenied={onDenied} /> : null}
            </TabsContent>
          </Tabs>
        )}
      </div>
    </AppShell>
  );
}

export default AdminPage;
