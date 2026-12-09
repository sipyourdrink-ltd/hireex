/**
 * Typed client for the operator/admin console (Sections 1-5) and user operator
 * visibility disclosure. Uses `buildApiUrl` so `NEXT_PUBLIC_API_BASE` works
 * across root and `/api` single-image deployments.
 */

import { buildApiUrl } from "@/lib/api-base";

export interface OperatorContext {
  mode: "lite" | "multi_user";
  lite_mode: boolean;
  mail_configured: boolean;
  visible_sections: string[];
  is_sample?: boolean;
}

export interface OperatorModelStatus {
  provider: "local" | "openai_compatible";
  model: string;
  host: string;
  key_set: boolean;
  status: "ok" | "not_checked" | "needs_action";
  last_checked_at: string | null;
  last_check_ok: boolean | null;
  last_check_latency_ms: number | null;
  last_check_reply: string | null;
  last_check_message: string;
  is_sample?: boolean;
}

export interface OperatorModelCheckInput {
  provider: "local" | "openai_compatible";
  base_url?: string;
  model: string;
  api_key?: string;
  save_config?: boolean;
  prompt?: string;
}

export interface OperatorModelCheckResult {
  ok: boolean;
  reply: string | null;
  latency_ms: number;
  message: string;
  checked_at: string;
  provider: "local" | "openai_compatible";
  model: string;
  host: string;
  key_set: boolean;
  status: "ok" | "not_checked" | "needs_action";
}

export interface BackgroundJobRunLog {
  started_at: string | null;
  finished_at: string | null;
  ok: boolean;
  duration_ms: number | null;
  message: string;
}

export interface BackgroundJobItem {
  task_id: string;
  scope: "maintenance" | "discovery";
  purpose: string;
  period_seconds: number;
  enabled: boolean;
  running: boolean;
  uses_user_key: boolean;
  run_now_allowed: boolean;
  run_now_blocked_reason: string | null;
  status: "idle" | "running" | "disabled" | "needs_action";
  status_explanation: string;
  last_run_at: string | null;
  last_result: "ok" | "failed" | "never";
  last_duration_ms: number | null;
  next_run_at: string | null;
  next_run_label: string;
  recent_runs: BackgroundJobRunLog[];
}

export interface BackgroundJobRunNowResult {
  task_id: string;
  started: boolean;
  already_running: boolean;
  ok: boolean;
  rows_touched: number;
  duration_ms: number;
  message: string;
}

export interface UserActivityCounts {
  postings_found: number;
  postings_scored: number;
  postings_tracked: number;
  discovery_runs: number;
}

export interface OperatorUserRow {
  id: string;
  email: string;
  role: "admin" | "user";
  state: "active" | "deactivated" | "pending_delete";
  is_last_admin: boolean;
  last_seen_at: string | null;
  created_at: string | null;
  deactivated_at: string | null;
  pending_delete_at: string | null;
  delete_after_at: string | null;
  counts: UserActivityCounts;
  status_explanation: string;
}

export interface OperatorInviteRow {
  id: string;
  email: string;
  status: "pending" | "accepted" | "withdrawn" | "expired";
  invite_url: string | null;
  sent_via_email: boolean;
  expires_at: string | null;
  created_at: string | null;
  withdrawn_at: string | null;
}

export interface UserPipelineAttemptSummary {
  id: string;
  trigger_kind: string;
  phase: string;
  queued_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  duration_seconds: number;
  outcome_reason: string;
  sources_checked: number;
  postings_found: number;
  postings_new: number;
}

export interface UserPipelineErrorItem {
  category: string;
  occurred_at: string | null;
  reason: string;
}

export interface UserPipelineOverview {
  user_id: string;
  email: string;
  state: string;
  counts: UserActivityCounts;
  last_attempt: UserPipelineAttemptSummary | null;
  recent_errors: UserPipelineErrorItem[];
  can_admin_run_discovery: boolean;
  admin_run_blocked_reason: string | null;
  status_explanation: string;
  is_sample?: boolean;
}

export interface DiscoveryQueueItem {
  attempt_id: string;
  user_id: string;
  user_email: string;
  trigger_kind: string;
  queued_at: string | null;
  waiting_reason: string;
}

export interface SourceFailureGroup {
  source_name: string;
  source_label: string;
  failure_count: number;
  affected_users_count: number;
  latest_error_category: string;
  latest_message: string;
  last_failed_at: string | null;
}

export interface DiscoveryMonitorData {
  paused: boolean;
  paused_at: string | null;
  pause_reason: string | null;
  active_count: number;
  status_explanation: string;
  queue: DiscoveryQueueItem[];
  source_failures: SourceFailureGroup[];
  is_sample?: boolean;
}

export interface UserOperatorVisibility {
  summary: string;
  visible_to_operator: string[];
  never_visible_to_operator: string[];
  admin_started_runs: {
    attempt_id: string;
    queued_at: string | null;
    started_at: string | null;
    finished_at: string | null;
    phase: string;
  }[];
  is_sample?: boolean;
}

export const SAMPLE_OPERATOR_CONTEXT: OperatorContext = {
  mode: "multi_user",
  lite_mode: false,
  mail_configured: false,
  visible_sections: [
    "model_check",
    "jobs",
    "users",
    "pipeline",
    "discovery_monitor",
  ],
  is_sample: true,
};

export const SAMPLE_OPERATOR_MODEL_STATUS: OperatorModelStatus = {
  provider: "local",
  model: "",
  host: "localhost:11434",
  key_set: false,
  status: "not_checked",
  last_checked_at: null,
  last_check_ok: null,
  last_check_latency_ms: null,
  last_check_reply: null,
  last_check_message:
    "Choose a local model or enter an operator provider key to run a check.",
  is_sample: true,
};

export const SAMPLE_BACKGROUND_JOBS: BackgroundJobItem[] = [
  {
    task_id: "scheduler_heartbeat",
    scope: "discovery",
    purpose:
      "Writes a one-minute heartbeat confirming the background scheduler is alive.",
    period_seconds: 60,
    enabled: true,
    running: false,
    uses_user_key: false,
    run_now_allowed: true,
    run_now_blocked_reason: null,
    status: "idle",
    status_explanation: "This job completed normally on its last run.",
    last_run_at: "2026-12-03T06:55:00Z",
    last_result: "ok",
    last_duration_ms: 18,
    next_run_at: "2026-12-03T06:56:00Z",
    next_run_label: "2026-12-03T06:56:00Z",
    recent_runs: [
      {
        started_at: "2026-12-03T06:55:00Z",
        finished_at: "2026-12-03T06:55:00Z",
        ok: true,
        duration_ms: 18,
        message: "Completed normally (1 item(s) updated).",
      },
    ],
  },
  {
    task_id: "verify_jobs_sweep",
    scope: "maintenance",
    purpose:
      "Re-checks live job posting URLs and archives listings that have closed.",
    period_seconds: 21600,
    enabled: true,
    running: false,
    uses_user_key: false,
    run_now_allowed: true,
    run_now_blocked_reason: null,
    status: "idle",
    status_explanation:
      "This job is enabled and waiting for its next scheduled run.",
    last_run_at: null,
    last_result: "never",
    last_duration_ms: null,
    next_run_at: "2026-12-03T12:00:00Z",
    next_run_label: "2026-12-03T12:00:00Z",
    recent_runs: [],
  },
  {
    task_id: "user_scheduled_discovery",
    scope: "discovery",
    purpose:
      "Runs each user's scheduled discovery and scoring on their own configured keys.",
    period_seconds: 60,
    enabled: true,
    running: false,
    uses_user_key: true,
    run_now_allowed: false,
    run_now_blocked_reason:
      "Follows each user's own schedule because it may use a user's key.",
    status: "idle",
    status_explanation:
      "This job is enabled and waiting for its next scheduled run.",
    last_run_at: null,
    last_result: "never",
    last_duration_ms: null,
    next_run_at: "2026-12-03T06:56:00Z",
    next_run_label: "2026-12-03T06:56:00Z",
    recent_runs: [],
  },
];

export const SAMPLE_OPERATOR_USERS: OperatorUserRow[] = [
  {
    id: "00000000-0000-0000-0000-000000000001",
    email: "operator@example.com",
    role: "admin",
    state: "active",
    is_last_admin: true,
    last_seen_at: "2026-12-03T06:50:00Z",
    created_at: "2026-11-01T09:00:00Z",
    deactivated_at: null,
    pending_delete_at: null,
    delete_after_at: null,
    counts: {
      postings_found: 42,
      postings_scored: 18,
      postings_tracked: 5,
      discovery_runs: 6,
    },
    status_explanation: "Active account with normal sign-in access.",
  },
  {
    id: "00000000-0000-0000-0000-000000000002",
    email: "alex@example.com",
    role: "user",
    state: "active",
    is_last_admin: false,
    last_seen_at: "2026-12-02T19:10:00Z",
    created_at: "2026-11-15T12:00:00Z",
    deactivated_at: null,
    pending_delete_at: null,
    delete_after_at: null,
    counts: {
      postings_found: 24,
      postings_scored: 0,
      postings_tracked: 3,
      discovery_runs: 4,
    },
    status_explanation: "Active account with normal sign-in access.",
  },
];

export const SAMPLE_OPERATOR_INVITES: OperatorInviteRow[] = [
  {
    id: "inv-sample-1",
    email: "colleague@example.com",
    status: "pending",
    invite_url: "http://localhost:3000/welcome?invite=sample-token",
    sent_via_email: false,
    expires_at: "2026-12-10T06:00:00Z",
    created_at: "2026-12-02T09:00:00Z",
    withdrawn_at: null,
  },
];

export const SAMPLE_DISCOVERY_MONITOR: DiscoveryMonitorData = {
  paused: false,
  paused_at: null,
  pause_reason: null,
  active_count: 0,
  status_explanation:
    "Discovery is accepting new runs and the queue is currently empty.",
  queue: [],
  source_failures: [],
  is_sample: true,
};

export const SAMPLE_USER_VISIBILITY: UserOperatorVisibility = {
  summary:
    "Your server operator can see only activity counts, account state, run statuses, sanitized errors, and timestamps.",
  visible_to_operator: [
    "Account role, state (active, deactivated, or pending removal), and last-seen time",
    "Counts of postings found, scored, and tracked, plus discovery run counts",
    "Discovery run status, duration, and sanitized one-line error categories",
  ],
  never_visible_to_operator: [
    "Your CV file or profile text",
    "Your application notes or fit feedback",
    "Your individual posting scores or match reasons",
    "Your AI provider or search API keys",
  ],
  admin_started_runs: [],
  is_sample: true,
};

async function opJson<T>(
  path: string,
  init?: RequestInit,
): Promise<{ ok: true; data: T } | { ok: false; status: number; detail: string }> {
  try {
    const resp = await fetch(buildApiUrl(path), {
      credentials: "include",
      ...init,
      headers: {
        "Content-Type": "application/json",
        ...(init?.headers ?? {}),
      },
    });
    if (!resp.ok) {
      let detail = `Request failed with status ${resp.status}.`;
      try {
        const body = (await resp.json()) as { detail?: unknown };
        if (typeof body.detail === "string") {
          detail = body.detail;
        }
      } catch {
        // Ignore non-JSON error body.
      }
      return { ok: false, status: resp.status, detail };
    }
    return { ok: true, data: (await resp.json()) as T };
  } catch {
    return {
      ok: false,
      status: 0,
      detail: "Backend API is not reachable right now.",
    };
  }
}

export async function fetchOperatorContext(): Promise<OperatorContext> {
  const res = await opJson<OperatorContext>("/admin/operator/context");
  return res.ok ? { ...res.data, is_sample: false } : SAMPLE_OPERATOR_CONTEXT;
}

export async function fetchOperatorModelStatus(): Promise<OperatorModelStatus> {
  const res = await opJson<OperatorModelStatus>("/admin/operator/model-check");
  return res.ok
    ? { ...res.data, is_sample: false }
    : SAMPLE_OPERATOR_MODEL_STATUS;
}

export async function runOperatorModelCheck(
  input: OperatorModelCheckInput,
): Promise<
  | { ok: true; result: OperatorModelCheckResult }
  | { ok: false; detail: string }
> {
  const res = await opJson<OperatorModelCheckResult>(
    "/admin/operator/model-check",
    {
      method: "POST",
      body: JSON.stringify(input),
    },
  );
  return res.ok
    ? { ok: true, result: res.data }
    : { ok: false, detail: res.detail };
}

export async function fetchBackgroundJobs(): Promise<{
  items: BackgroundJobItem[];
  is_sample: boolean;
}> {
  const res = await opJson<{ items: BackgroundJobItem[] }>(
    "/admin/operator/jobs",
  );
  if (res.ok) {
    return { items: res.data.items, is_sample: false };
  }
  return { items: SAMPLE_BACKGROUND_JOBS, is_sample: true };
}

export async function toggleBackgroundJob(
  taskId: string,
  enabled: boolean,
): Promise<{ ok: boolean; job?: BackgroundJobItem; detail?: string }> {
  const res = await opJson<BackgroundJobItem>(
    `/admin/operator/jobs/${encodeURIComponent(taskId)}`,
    {
      method: "PUT",
      body: JSON.stringify({ enabled }),
    },
  );
  return res.ok
    ? { ok: true, job: res.data }
    : { ok: false, detail: res.detail };
}

export async function runBackgroundJobNow(
  taskId: string,
): Promise<{ ok: boolean; result?: BackgroundJobRunNowResult; detail?: string }> {
  const res = await opJson<BackgroundJobRunNowResult>(
    `/admin/operator/jobs/${encodeURIComponent(taskId)}/run-now`,
    { method: "POST" },
  );
  return res.ok
    ? { ok: true, result: res.data }
    : { ok: false, detail: res.detail };
}

export async function fetchOperatorUsers(): Promise<{
  users: OperatorUserRow[];
  invites: OperatorInviteRow[];
  is_sample: boolean;
}> {
  const res = await opJson<{
    users: OperatorUserRow[];
    invites: OperatorInviteRow[];
  }>("/admin/operator/users");
  if (res.ok) {
    return { ...res.data, is_sample: false };
  }
  return {
    users: SAMPLE_OPERATOR_USERS,
    invites: SAMPLE_OPERATOR_INVITES,
    is_sample: true,
  };
}

export async function createOperatorInvite(
  email: string,
  options?: { expires_in_hours?: number; send_email?: boolean },
): Promise<{ ok: boolean; invite?: OperatorInviteRow; detail?: string }> {
  const res = await opJson<OperatorInviteRow>("/admin/operator/invites", {
    method: "POST",
    body: JSON.stringify({
      email,
      expires_in_hours: options?.expires_in_hours ?? 168,
      send_email: Boolean(options?.send_email),
    }),
  });
  return res.ok
    ? { ok: true, invite: res.data }
    : { ok: false, detail: res.detail };
}

export async function withdrawOperatorInvite(
  inviteId: string,
): Promise<{ ok: boolean; detail?: string }> {
  const res = await opJson(`/admin/operator/invites/${inviteId}/withdraw`, {
    method: "POST",
  });
  return res.ok ? { ok: true } : { ok: false, detail: res.detail };
}

export async function deactivateOperatorUser(
  userId: string,
): Promise<{ ok: boolean; message?: string; detail?: string }> {
  const res = await opJson<{ message: string }>(
    `/admin/operator/users/${userId}/deactivate`,
    { method: "POST" },
  );
  return res.ok
    ? { ok: true, message: res.data.message }
    : { ok: false, detail: res.detail };
}

export async function reactivateOperatorUser(
  userId: string,
): Promise<{ ok: boolean; message?: string; detail?: string }> {
  const res = await opJson<{ message: string }>(
    `/admin/operator/users/${userId}/reactivate`,
    { method: "POST" },
  );
  return res.ok
    ? { ok: true, message: res.data.message }
    : { ok: false, detail: res.detail };
}

export async function changeOperatorUserRole(
  userId: string,
  role: "user" | "admin",
): Promise<{ ok: boolean; message?: string; detail?: string }> {
  const res = await opJson<{ message: string }>(
    `/admin/operator/users/${userId}/role`,
    {
      method: "POST",
      body: JSON.stringify({ role }),
    },
  );
  return res.ok
    ? { ok: true, message: res.data.message }
    : { ok: false, detail: res.detail };
}

export async function scheduleOperatorUserDelete(
  userId: string,
  confirmEmail: string,
  undoSeconds: number,
): Promise<{ ok: boolean; message?: string; delete_after_at?: string; detail?: string }> {
  const res = await opJson<{ message: string; delete_after_at: string }>(
    `/admin/operator/users/${userId}/delete`,
    {
      method: "POST",
      body: JSON.stringify({
        confirm_email: confirmEmail,
        undo_seconds: undoSeconds,
      }),
    },
  );
  return res.ok
    ? {
        ok: true,
        message: res.data.message,
        delete_after_at: res.data.delete_after_at,
      }
    : { ok: false, detail: res.detail };
}

export async function undoOperatorUserDelete(
  userId: string,
): Promise<{ ok: boolean; message?: string; detail?: string }> {
  const res = await opJson<{ message: string }>(
    `/admin/operator/users/${userId}/undo-delete`,
    { method: "POST" },
  );
  return res.ok
    ? { ok: true, message: res.data.message }
    : { ok: false, detail: res.detail };
}

export async function fetchUserPipelineOverview(
  userId: string,
): Promise<UserPipelineOverview | null> {
  const res = await opJson<UserPipelineOverview>(
    `/admin/operator/users/${userId}/pipeline`,
  );
  if (res.ok) {
    return { ...res.data, is_sample: false };
  }
  const fallbackUser = SAMPLE_OPERATOR_USERS.find((u) => u.id === userId);
  if (!fallbackUser) {
    return null;
  }
  return {
    user_id: fallbackUser.id,
    email: fallbackUser.email,
    state: fallbackUser.state,
    counts: fallbackUser.counts,
    last_attempt: null,
    recent_errors: [],
    can_admin_run_discovery: true,
    admin_run_blocked_reason: null,
    status_explanation: "No discovery attempts have run for this user yet.",
    is_sample: true,
  };
}

export async function startAdminDiscoveryForUser(
  userId: string,
): Promise<{ ok: boolean; message?: string; detail?: string }> {
  const res = await opJson<{ message: string }>(
    `/admin/operator/users/${userId}/run-discovery`,
    { method: "POST" },
  );
  return res.ok
    ? { ok: true, message: res.data.message }
    : { ok: false, detail: res.detail };
}

export async function fetchDiscoveryMonitor(): Promise<DiscoveryMonitorData> {
  const res = await opJson<DiscoveryMonitorData>(
    "/admin/operator/discovery/monitor",
  );
  return res.ok ? { ...res.data, is_sample: false } : SAMPLE_DISCOVERY_MONITOR;
}

export async function removeQueuedDiscoveryRun(
  attemptId: string,
): Promise<{ ok: boolean; detail?: string }> {
  const res = await opJson(`/admin/operator/discovery/queue/${attemptId}`, {
    method: "DELETE",
  });
  return res.ok ? { ok: true } : { ok: false, detail: res.detail };
}

export async function pauseDiscoveryRuns(
  reason?: string,
): Promise<{ ok: boolean; monitor?: DiscoveryMonitorData; detail?: string }> {
  const res = await opJson<DiscoveryMonitorData>(
    "/admin/operator/discovery/pause",
    {
      method: "POST",
      body: JSON.stringify({ reason: reason ?? null }),
    },
  );
  return res.ok
    ? { ok: true, monitor: res.data }
    : { ok: false, detail: res.detail };
}

export async function resumeDiscoveryRuns(): Promise<{
  ok: boolean;
  monitor?: DiscoveryMonitorData;
  detail?: string;
}> {
  const res = await opJson<DiscoveryMonitorData>(
    "/admin/operator/discovery/resume",
    { method: "POST" },
  );
  return res.ok
    ? { ok: true, monitor: res.data }
    : { ok: false, detail: res.detail };
}

export async function fetchUserOperatorVisibility(): Promise<UserOperatorVisibility> {
  const res = await opJson<UserOperatorVisibility>("/me/operator-visibility");
  return res.ok ? { ...res.data, is_sample: false } : SAMPLE_USER_VISIBILITY;
}

export interface InviteTokenInfo {
  status: "pending" | "accepted";
  email: string;
  expires_at: string | null;
}

export interface InviteAcceptResponse {
  status: "accepted";
  email: string;
  sign_in_sent: boolean;
  message: string;
}

export async function inspectInviteToken(
  token: string,
): Promise<
  | { ok: true; invite: InviteTokenInfo }
  | { ok: false; status: number; detail: string }
> {
  const res = await opJson<InviteTokenInfo>(
    `/auth/invite/${encodeURIComponent(token)}`,
  );
  return res.ok
    ? { ok: true, invite: res.data }
    : { ok: false, status: res.status, detail: res.detail };
}

export async function acceptInviteToken(
  token: string,
): Promise<
  | { ok: true; result: InviteAcceptResponse }
  | { ok: false; status: number; detail: string }
> {
  const res = await opJson<InviteAcceptResponse>("/auth/invite/accept", {
    method: "POST",
    body: JSON.stringify({ token, next: "/welcome" }),
  });
  return res.ok
    ? { ok: true, result: res.data }
    : { ok: false, status: res.status, detail: res.detail };
}
