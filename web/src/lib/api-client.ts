/**
 * Typed HTTP client for the Hireex FastAPI backend.
 *
 * Every fetch gracefully falls back to clearly marked sample data when the
 * backend is offline or unauthenticated, so every screen opens cleanly and
 * explains what is missing.
 */

import {
  SAMPLE_ALERT_PREFS,
  SAMPLE_ALERTS,
  SAMPLE_ATTEMPTS,
  SAMPLE_ATTEMPT_EVENTS,
  SAMPLE_DISCOVERY_STATUS,
  SAMPLE_INVITATIONS,
  SAMPLE_MAIL_HEALTH,
  SAMPLE_OPERATOR_OVERVIEW,
  SAMPLE_POSTINGS,
  SAMPLE_PROFILE,
  SAMPLE_SOURCES,
} from "@/lib/sample-data";
import type {
  AdminDiscoveryOverview,
  AlertEntry,
  AlertList,
  AlertPreferences,
  CandidateProfileData,
  DiscoveryAttempt,
  DiscoveryAttemptEvent,
  DiscoveryAttemptList,
  DiscoverySchedule,
  DiscoveryStatus,
  InvitationRow,
  JobListResponse,
  OperatorMailHealth,
  PostingFieldsPayload,
  SettingsPayload,
  SourceDescriptor,
  UserAction,
} from "@/lib/types";

export function getApiBase(): string {
  const configured = process.env.NEXT_PUBLIC_API_BASE;
  if (configured !== undefined && configured !== "") {
    return configured.replace(/\/+$/, "");
  }
  if (typeof window !== "undefined" && window.location) {
    const { hostname, port, origin } = window.location;
    // Local dev (`make front` / `next dev` on localhost:3000) talks to the API on :8000.
    if ((hostname === "localhost" || hostname === "127.0.0.1") && port === "3000") {
      return "http://localhost:8000";
    }
    // Reverse-proxied VPS deployments serve API and web from the same origin.
    if (origin && origin !== "null") {
      return "";
    }
  }
  return "http://localhost:8000";
}

/**
 * Presentation helpers for source attribution (UI Rules §5).
 *
 * - Remote OK: link uses NO `nofollow` rel attribute.
 * - TechCrunch: name links to the full article, item text is unchanged.
 */
export function getSourceAttribution(
  source: string | null | undefined,
  postingUrl: string | null | undefined,
): { label: string; href: string | null; rel: string } {
  const key = (source || "").toLowerCase();
  const labels: Record<string, string> = {
    remoteok: "Remote OK",
    wwr: "We Work Remotely",
    greenhouse: "Greenhouse",
    lever: "Lever",
    ashby: "Ashby",
    workable: "Workable",
    techcrunch: "TechCrunch",
  };
  const label = labels[key] || (source ? source : "Direct source");
  const href = postingUrl || null;
  // Remote OK requires no `nofollow` (and benefits from referral attribution).
  const rel = key === "remoteok" ? "noopener" : "noopener noreferrer";
  return { label, href, rel };
}

/** Neutral, psychologically safe status labels (UI Rules §3). */
export function getActionLabel(action: UserAction | null): string {
  switch (action) {
    case "applied":
      return "Applied";
    case "next":
      return "Shortlisted";
    case "interview":
      return "Interviewing";
    case "offer":
      return "Offer";
    case "rejected":
      return "Closed";
    case "skipped":
      return "Skipped";
    default:
      return "Unreviewed";
  }
}

async function apiJson<T>(
  path: string,
  init?: RequestInit,
): Promise<{ ok: true; data: T } | { ok: false; status: number; detail: string }> {
  try {
    const resp = await fetch(`${getApiBase()}${path}`, {
      credentials: "include",
      ...init,
      headers: {
        ...(init?.body instanceof FormData
          ? {}
          : { "Content-Type": "application/json" }),
        ...(init?.headers ?? {}),
      },
    });
    if (!resp.ok) {
      let detail = `Request returned status ${resp.status}.`;
      try {
        const body = (await resp.json()) as { detail?: unknown };
        if (typeof body.detail === "string") {
          detail = body.detail;
        }
      } catch {
        // Ignore non-JSON error bodies.
      }
      return { ok: false, status: resp.status, detail };
    }
    if (resp.status === 204) {
      return { ok: true, data: undefined as T };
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

export async function fetchJobs(params?: {
  q?: string;
  source_in?: string;
  work_type_in?: string;
  action?: string;
  min_score?: number;
  posted_after?: string;
  sort?: string;
  limit?: number;
  offset?: number;
}): Promise<JobListResponse> {
  const qs = new URLSearchParams();
  if (params?.q) qs.set("q", params.q);
  if (params?.source_in) qs.set("source_in", params.source_in);
  if (params?.work_type_in) qs.set("work_type_in", params.work_type_in);
  if (params?.action) qs.set("action", params.action);
  if (params?.min_score !== undefined)
    qs.set("min_score", String(params.min_score));
  if (params?.posted_after) qs.set("posted_after", params.posted_after);
  if (params?.sort) qs.set("sort", params.sort);
  if (params?.limit !== undefined) qs.set("limit", String(params.limit));
  if (params?.offset !== undefined) qs.set("offset", String(params.offset));

  const query = qs.toString() ? `?${qs.toString()}` : "";
  const res = await apiJson<JobListResponse>(`/jobs${query}`);
  if (res.ok) {
    return { ...res.data, is_sample: false };
  }
  return {
    items: SAMPLE_POSTINGS,
    total: SAMPLE_POSTINGS.length,
    is_sample: true,
  };
}

export async function postJobAction(
  jobId: number,
  action: UserAction,
  reason?: string | null,
): Promise<boolean> {
  const res = await apiJson(`/jobs/${jobId}/action`, {
    method: "POST",
    body: JSON.stringify({ action, reason: reason ?? null }),
  });
  return res.ok;
}

export async function postBulkJobAction(
  ids: number[],
  action: UserAction,
  reason?: string | null,
): Promise<boolean> {
  const res = await apiJson(`/jobs/bulk/action`, {
    method: "POST",
    body: JSON.stringify({ ids, action, reason: reason ?? null }),
  });
  return res.ok;
}

export async function fetchProfile(): Promise<{
  profile: CandidateProfileData;
  is_sample: boolean;
}> {
  const res = await apiJson<CandidateProfileData>("/settings/profile");
  if (res.ok && res.data?.candidateProfile) {
    return { profile: res.data, is_sample: false };
  }
  return { profile: SAMPLE_PROFILE, is_sample: true };
}

export async function saveProfile(
  profile: CandidateProfileData,
): Promise<{ saved: boolean; message: string }> {
  const res = await apiJson<CandidateProfileData>("/settings/profile", {
    method: "PUT",
    body: JSON.stringify(profile),
  });
  if (res.ok) {
    return { saved: true, message: "Profile saved." };
  }
  return {
    saved: false,
    message:
      "Saved in this browser for now. Connect the backend API to sync across sessions.",
  };
}

export async function fetchSources(): Promise<{
  sources: SourceDescriptor[];
  is_sample: boolean;
}> {
  const res = await apiJson<{ data: SourceDescriptor[] }>("/sources");
  if (res.ok && Array.isArray(res.data?.data)) {
    return { sources: res.data.data, is_sample: false };
  }
  return { sources: SAMPLE_SOURCES, is_sample: true };
}

export async function fetchSettings(): Promise<{
  settings: SettingsPayload;
  is_sample: boolean;
}> {
  const res = await apiJson<SettingsPayload>("/settings");
  if (res.ok) {
    return { settings: res.data, is_sample: false };
  }
  return {
    settings: {
      backend: "openrouter",
      model_default: "",
      model_fallback: "",
      base_url: "https://openrouter.ai/api/v1",
      prefilter_model: null,
      openrouter_api_key: null,
      tavily_api_key: null,
      source_enabled: Object.fromEntries(
        SAMPLE_SOURCES.map((s) => [s.name, s.enabled]),
      ),
      auto_pipeline: false,
    },
    is_sample: true,
  };
}

export async function saveSettings(
  payload: SettingsPayload,
): Promise<{ ok: boolean; detail?: string }> {
  const res = await apiJson<SettingsPayload>("/settings", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  return res.ok ? { ok: true } : { ok: false, detail: res.detail };
}

export async function fetchDiscoveryStatus(): Promise<DiscoveryStatus> {
  const res = await apiJson<DiscoveryStatus>("/discovery/status");
  if (res.ok) {
    return { ...res.data, is_sample: false };
  }
  return SAMPLE_DISCOVERY_STATUS;
}

export async function startDiscoveryAttempt(limits?: {
  max_duration_seconds?: number;
  max_network_requests?: number;
  max_model_tokens?: number;
}): Promise<{ ok: boolean; attempt?: DiscoveryAttempt; detail?: string }> {
  const res = await apiJson<{ attempt: DiscoveryAttempt; already_running: boolean }>(
    "/discovery/attempts",
    {
      method: "POST",
      body: JSON.stringify(limits ?? {}),
    },
  );
  if (res.ok) {
    return { ok: true, attempt: res.data.attempt };
  }
  return { ok: false, detail: res.detail };
}

export async function stopDiscoveryAttempt(
  attemptId: string,
  admin = false,
): Promise<{ ok: boolean; attempt?: DiscoveryAttempt; detail?: string }> {
  const path = admin
    ? `/admin/discovery/attempts/${attemptId}/stop`
    : `/discovery/attempts/${attemptId}/stop`;
  const res = await apiJson<DiscoveryAttempt>(path, { method: "POST" });
  if (res.ok) {
    return { ok: true, attempt: res.data };
  }
  return { ok: false, detail: res.detail };
}

export async function updateDiscoverySchedule(
  update: Partial<DiscoverySchedule>,
): Promise<{ ok: boolean; schedule?: DiscoverySchedule; detail?: string }> {
  const res = await apiJson<DiscoverySchedule>("/discovery/schedule", {
    method: "PUT",
    body: JSON.stringify(update),
  });
  if (res.ok) {
    return { ok: true, schedule: res.data };
  }
  return { ok: false, detail: res.detail };
}

export async function fetchDiscoveryAttempts(params?: {
  outcome?: string;
  limit?: number;
  offset?: number;
  admin?: boolean;
}): Promise<DiscoveryAttemptList> {
  const qs = new URLSearchParams();
  if (params?.outcome && params.outcome !== "all") {
    qs.set("outcome", params.outcome);
  }
  qs.set("limit", String(params?.limit ?? 10));
  qs.set("offset", String(params?.offset ?? 0));
  const base = params?.admin
    ? "/admin/discovery/attempts"
    : "/discovery/attempts";
  const res = await apiJson<DiscoveryAttemptList>(`${base}?${qs.toString()}`);
  if (res.ok) {
    return { ...res.data, is_sample: false };
  }
  const filtered =
    params?.outcome && params.outcome !== "all"
      ? SAMPLE_ATTEMPTS.filter((a) => a.phase === params.outcome)
      : SAMPLE_ATTEMPTS;
  const offset = params?.offset ?? 0;
  const limit = params?.limit ?? 10;
  const page = filtered.slice(offset, offset + limit);
  return {
    items: page,
    total: filtered.length,
    limit,
    offset,
    has_more: offset + page.length < filtered.length,
    is_sample: true,
  };
}

export async function fetchDiscoveryAttemptEvents(
  attemptId: string,
  admin = false,
): Promise<DiscoveryAttemptEvent[]> {
  const path = admin
    ? `/admin/discovery/attempts/${attemptId}/events`
    : `/discovery/attempts/${attemptId}/events`;
  const res = await apiJson<{ attempt_id: string; items: DiscoveryAttemptEvent[] }>(
    path,
  );
  if (res.ok) {
    return res.data.items;
  }
  return SAMPLE_ATTEMPT_EVENTS[attemptId] ?? [];
}

export async function fetchAdminOverview(): Promise<AdminDiscoveryOverview> {
  const res = await apiJson<AdminDiscoveryOverview>("/admin/discovery/overview");
  if (res.ok) {
    return { ...res.data, is_sample: false };
  }
  return SAMPLE_OPERATOR_OVERVIEW;
}

export async function fetchInvitations(): Promise<{
  items: InvitationRow[];
  is_sample: boolean;
}> {
  const res = await apiJson<{ items?: InvitationRow[]; data?: InvitationRow[] }>(
    "/admin/invitations",
  );
  if (res.ok) {
    const rows = res.data.items ?? res.data.data ?? [];
    return { items: rows, is_sample: false };
  }
  return { items: SAMPLE_INVITATIONS, is_sample: true };
}

export async function inviteUser(
  email: string,
): Promise<{ ok: boolean; detail?: string }> {
  const res = await apiJson("/admin/invitations/invite", {
    method: "POST",
    body: JSON.stringify({ email, send_now: true }),
  });
  return res.ok ? { ok: true } : { ok: false, detail: res.detail };
}

export async function removeInvitation(
  id: string,
): Promise<{ ok: boolean; detail?: string }> {
  const res = await apiJson(`/admin/invitations/${id}`, {
    method: "DELETE",
  });
  return res.ok ? { ok: true } : { ok: false, detail: res.detail };
}

export async function checkApiHealth(): Promise<{
  reachable: boolean;
  detail: string;
}> {
  const res = await apiJson<{ status?: string }>("/healthz");
  if (res.ok) {
    return { reachable: true, detail: "Backend API is responding normally." };
  }
  return {
    reachable: false,
    detail:
      "Backend API is not responding yet. Start it with `make all` or `docker compose up -d`.",
  };
}

export interface UserPreferencesData {
  followed_companies: string[];
  keywords: string[];
  enabled_sources: Record<string, boolean>;
}

export async function fetchUserPreferences(): Promise<{
  ok: boolean;
  data?: UserPreferencesData;
}> {
  const res = await apiJson<UserPreferencesData>("/me/data/preferences");
  return res.ok ? { ok: true, data: res.data } : { ok: false };
}

export async function saveUserPreferences(
  prefs: UserPreferencesData,
): Promise<{ ok: boolean; detail?: string }> {
  const res = await apiJson<UserPreferencesData>("/me/data/preferences", {
    method: "PUT",
    body: JSON.stringify(prefs),
  });
  return res.ok ? { ok: true } : { ok: false, detail: res.detail };
}

export async function postFitFeedback(
  postingId: number,
  roleTitle: string,
  note: string,
): Promise<{ ok: boolean; detail?: string }> {
  const res = await apiJson<{ saved: boolean }>("/me/data/feedback", {
    method: "POST",
    body: JSON.stringify({
      posting_id: postingId,
      role_title: roleTitle,
      note,
    }),
  });
  return res.ok ? { ok: true } : { ok: false, detail: res.detail };
}

export async function exportAllUserData(): Promise<
  | { ok: true; data: Record<string, unknown> }
  | { ok: false; detail: string }
> {
  const res = await apiJson<Record<string, unknown>>("/me/data/export");
  if (res.ok) {
    return { ok: true, data: res.data };
  }
  return { ok: false, detail: res.detail };
}

export async function deleteAllUserData(
  confirm: string,
): Promise<{ ok: boolean; detail?: string; deleted_counts?: Record<string, number> }> {
  const res = await apiJson<{
    deleted: boolean;
    deleted_counts?: Record<string, number>;
  }>("/me/data", {
    method: "DELETE",
    body: JSON.stringify({ confirm }),
  });
  if (res.ok) {
    return { ok: true, deleted_counts: res.data.deleted_counts };
  }
  return { ok: false, detail: res.detail };
}

export async function fetchAlertPreferences(): Promise<AlertPreferences> {
  const res = await apiJson<AlertPreferences>("/alerts/preferences");
  if (res.ok) {
    return { ...res.data, is_sample: false };
  }
  return SAMPLE_ALERT_PREFS;
}

export async function saveAlertPreferences(
  update: Partial<AlertPreferences>,
): Promise<{ ok: boolean; prefs?: AlertPreferences }> {
  const res = await apiJson<AlertPreferences>("/alerts/preferences", {
    method: "PUT",
    body: JSON.stringify(update),
  });
  return res.ok ? { ok: true, prefs: res.data } : { ok: false };
}

export async function fetchAlerts(params?: {
  limit?: number;
  offset?: number;
}): Promise<AlertList> {
  const limit = params?.limit ?? 10;
  const offset = params?.offset ?? 0;
  const res = await apiJson<AlertList>(
    `/alerts?limit=${limit}&offset=${offset}`,
  );
  if (res.ok) {
    return { ...res.data, is_sample: false };
  }
  const page = SAMPLE_ALERTS.slice(offset, offset + limit);
  return {
    items: page,
    total: SAMPLE_ALERTS.length,
    limit,
    offset,
    has_more: offset + page.length < SAMPLE_ALERTS.length,
    is_sample: true,
  };
}

export async function markAlertDone(
  alertId: string,
): Promise<{ ok: boolean; entry?: AlertEntry }> {
  const res = await apiJson<AlertEntry>(`/alerts/${alertId}/done`, {
    method: "POST",
  });
  return res.ok ? { ok: true, entry: res.data } : { ok: false };
}

export async function markAllAlertsDone(): Promise<{
  ok: boolean;
  marked_done?: number;
}> {
  const res = await apiJson<{ marked_done: number }>("/alerts/done-all", {
    method: "POST",
  });
  return res.ok ? { ok: true, marked_done: res.data.marked_done } : { ok: false };
}

export async function stopEmailByToken(
  token: string,
): Promise<{ stopped: boolean; message: string }> {
  const res = await apiJson<{ stopped: boolean; message: string }>(
    `/alerts/stop-email?token=${encodeURIComponent(token)}`,
    { method: "GET" },
  );
  if (res.ok) {
    return res.data;
  }
  return {
    stopped: false,
    message:
      "Could not reach the server to verify this link. You can also turn off email summaries in Notifications settings.",
  };
}

export async function fetchOperatorMailHealth(): Promise<OperatorMailHealth> {
  const res = await apiJson<OperatorMailHealth>("/admin/alerts/mail-health");
  if (res.ok) {
    return { ...res.data, is_sample: false };
  }
  return SAMPLE_MAIL_HEALTH;
}

export async function fetchPostingFields(
  postingId: number,
  aiConfigured: boolean,
): Promise<PostingFieldsPayload> {
  const res = await apiJson<PostingFieldsPayload>(`/posting-fields/${postingId}`);
  if (res.ok) {
    return { ...res.data, is_sample: false };
  }
  return {
    posting_id: postingId,
    status: aiConfigured ? "pending" : "no_model",
    status_message: aiConfigured
      ? "Not structured yet. Run structuring to fill fields from the posting text."
      : "No AI model is configured. The posting remains usable with its raw text, and structured fields stay unknown until you enable a local model or add your own API key in Sources & AI.",
    fields: {
      role_title: null,
      company_title: null,
      role_location: null,
      work_type: null,
      salary_min: null,
      salary_max: null,
      salary_currency: null,
      keywords_extracted: null,
    },
    evidence: {},
    user_overridden_fields: [],
    model_used: null,
    tokens_used: 0,
    processed_at: null,
    is_sample: true,
  };
}

export async function savePostingFieldCorrection(
  postingId: number,
  corrections: Record<string, unknown>,
): Promise<{ ok: boolean; data?: PostingFieldsPayload }> {
  const res = await apiJson<PostingFieldsPayload>(`/posting-fields/${postingId}`, {
    method: "PATCH",
    body: JSON.stringify(corrections),
  });
  return res.ok ? { ok: true, data: res.data } : { ok: false };
}

export async function rerunPostingFields(
  postingId: number,
  postingText?: string,
): Promise<{ ok: boolean; data?: PostingFieldsPayload }> {
  const res = await apiJson<PostingFieldsPayload>(
    `/posting-fields/${postingId}/rerun`,
    {
      method: "POST",
      body: JSON.stringify({ posting_text: postingText ?? null }),
    },
  );
  return res.ok ? { ok: true, data: res.data } : { ok: false };
}

export async function rerunAllPostingFields(): Promise<{
  ok: boolean;
  message?: string;
}> {
  const res = await apiJson<{ message: string }>("/posting-fields/rerun-all", {
    method: "POST",
  });
  return res.ok ? { ok: true, message: res.data.message } : { ok: false };
}
