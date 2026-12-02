/* MT-19 admin API surface — TanStack Query hooks.
 *
 * Every hook hits the `/admin/*` endpoints behind the FastAPI
 * `Depends(require_admin)` mount. Client-side fetching is done via a
 * thin Next route handler proxy mounted under `/api/admin/*` (see
 * `web/src/app/api/admin/[...path]/route.ts`); the proxy forwards the
 * `hireex-session` cookie + the locale header so the backend treats
 * the request the same as any other authed call.
 *
 * All hooks return strongly-typed payloads — `unknown`/`any` is an
 * ESLint failure per `dev/coding_rules.md`. Mutations invalidate the
 * matching list query so the operator click reflects on next paint.
 *
 * MT-361: every mutation hook fires a Sonner toast on success/error so
 * the operator gets visible feedback (the previous "click → silent
 * invalidate" looked indistinguishable from a no-op button — the
 * source of the "actions inert" bug report).
 */
"use client";

import {
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { toast } from "sonner";

const PROXY_PREFIX = "/api/admin";

/** MT-361 — return a HTTP-aware error message, never expose tokens. */
function _shapeError(prefix: string, status: number): string {
  if (status === 401) return `${prefix}: not signed in.`;
  if (status === 403) return `${prefix}: admin access required.`;
  if (status === 404) return `${prefix}: not found.`;
  if (status === 429) return `${prefix}: rate limit hit, retry later.`;
  if (status >= 500) return `${prefix}: server error (${status}).`;
  return `${prefix}: request failed (${status}).`;
}

/** MT-961 — admin fetch error that preserves the HTTP status so the UI
 * can render a "backend returned 500" banner instead of a silent empty.
 */
export class AdminFetchError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "AdminFetchError";
    this.status = status;
  }
}

async function jget<T>(path: string): Promise<T> {
  const res = await fetch(`${PROXY_PREFIX}${path}`, {
    cache: "no-store",
    credentials: "include",
  });
  if (!res.ok) {
    throw new AdminFetchError(
      res.status,
      _shapeError(`admin GET ${path}`, res.status),
    );
  }
  return (await res.json()) as T;
}

async function jpost<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${PROXY_PREFIX}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : "{}",
    credentials: "include",
  });
  if (!res.ok) {
    throw new Error(_shapeError(`admin POST ${path}`, res.status));
  }
  return (await res.json()) as T;
}

async function jdelete<T>(path: string): Promise<T> {
  const res = await fetch(`${PROXY_PREFIX}${path}`, {
    method: "DELETE",
    credentials: "include",
  });
  if (!res.ok) {
    throw new Error(_shapeError(`admin DELETE ${path}`, res.status));
  }
  return (await res.json()) as T;
}

async function jput<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${PROXY_PREFIX}${path}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : "{}",
    credentials: "include",
  });
  if (!res.ok) {
    throw new Error(_shapeError(`admin PUT ${path}`, res.status));
  }
  return (await res.json()) as T;
}

// ---------------------------------------------------------------------------
// Dashboard
// ---------------------------------------------------------------------------

export type DashboardSnapshot = {
  mrr_cents: number;
  paying_users: number;
  churn_rate_30d: number;
  wallet_float_cents: number;
  or_cost_cents_actual: number;
  or_cost_cents_charged: number;
  implied_margin_cents: number;
  window_days: number;
};

export function useDashboard(windowDays = 30) {
  return useQuery<DashboardSnapshot>({
    queryKey: ["admin", "dashboard", windowDays],
    queryFn: () =>
      jget<DashboardSnapshot>(`/dashboard?window_days=${windowDays}`),
    staleTime: 30_000,
  });
}

// MT-967 — "today" status strip (5 cards above the dashboard tiles).
export type TodaySnapshot = {
  collected_today: number;
  scored_today: number;
  drain_backlog: number;
  time_to_score_p50_seconds: number | null;
  by_source: Record<string, number>;
};

export function useTodaySnapshot() {
  return useQuery<TodaySnapshot>({
    queryKey: ["admin", "dashboard", "today"],
    queryFn: () => jget<TodaySnapshot>(`/dashboard/today`),
    // Backend caches 30s; UI refreshes on the same cadence so the
    // strip stays roughly in lockstep with the cache.
    staleTime: 30_000,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
  });
}

// ---------------------------------------------------------------------------
// KPIs (MT-872)
// ---------------------------------------------------------------------------

export type KpiSeriesPoint = {
  /** ISO ``YYYY-MM-DD`` UTC bucket. */
  day: string;
  /** OR-spend series carries cents; signups series carries count. */
  cents?: number;
  count?: number;
};

export type KpiSnapshot = {
  mau: number;
  paid_users: number;
  mrr_cents: number;
  or_spend_24h_cents: number;
  drain_24h: number;
  /** 0..1 conversion rate across the last 30 d. */
  free_to_paid_30d: number;
  signups_30d_total: number;
  signups_30d_paid: number;
  or_spend_30d_series: KpiSeriesPoint[];
  signups_30d_series: KpiSeriesPoint[];
  window_days: number;
};

export function useKpis() {
  return useQuery<KpiSnapshot>({
    queryKey: ["admin", "kpis"],
    queryFn: () => jget<KpiSnapshot>("/kpis"),
    // 60s freshness — the backend caches the heavy SQL behind a 60s
    // TTL and the operator does not need sub-minute granularity.
    staleTime: 60_000,
  });
}

// ---------------------------------------------------------------------------
// Users
// ---------------------------------------------------------------------------

export type AdminUserRow = {
  id: string;
  email: string;
  plan: string;
  is_admin: boolean;
  is_ultra_admin: boolean;
  created_at: string | null;
  last_active_at: string | null;
  deleted_at: string | null;
  wallet_balance_cents: number;
  monthly_credit_cents: number;
  billing_customer_id: string | null;
  total_spend_cents: number;
  agent_runs_7d: number;
  // MT-979: Nerd Pack addon entitlement (read-only here; the toggle
  // lives on the per-user detail page). ``has_nerd_pack`` may be
  // ``undefined`` on older cached responses; the consumer treats
  // missing as ``false``.
  has_nerd_pack?: boolean;
  nerd_pack_until?: string | null;
};

export type UsersListResponse = {
  users: AdminUserRow[];
  limit: number;
  offset: number;
  /** MT-627: server-supplied next-page hint (true when page came back full). */
  has_more: boolean;
};

export function useAdminUsers(params: {
  q?: string;
  plan?: string;
  onlyActive?: boolean;
  limit?: number;
  offset?: number;
}) {
  const qs = new URLSearchParams();
  if (params.q) qs.set("q", params.q);
  if (params.plan) qs.set("plan", params.plan);
  qs.set("only_active", String(params.onlyActive ?? true));
  qs.set("limit", String(params.limit ?? 50));
  qs.set("offset", String(params.offset ?? 0));
  return useQuery<UsersListResponse>({
    queryKey: ["admin", "users", qs.toString()],
    queryFn: () => jget<UsersListResponse>(`/users?${qs}`),
    staleTime: 30_000,
  });
}

export function useUserAction(userId: string) {
  const qc = useQueryClient();
  return useMutation<
    { status: string; email: string },
    Error,
    { action: string; note?: string }
  >({
    mutationFn: ({ action, note }) =>
      jpost(`/users/${userId}/${action}`, { note }),
    onSuccess: (data, variables) => {
      toast.success(`${variables.action.replace(/-/g, " ")} → ${data.email}.`);
      qc.invalidateQueries({ queryKey: ["admin", "users"] }).catch(() => {});
    },
    onError: (e) => toast.error(e.message || "Action failed."),
  });
}

/* The admin "Send login link" mutation (MT-970) was removed on
 * 2026-08-15 along with its card. HireEx closed on 1 August 2026: the
 * GoTrue instance it drove is gone, so the only thing the hook could
 * still do was take an operator's typed-in address and post it at a
 * dead endpoint. The server route is gone with the rest of the
 * backend; nothing on the VPS answers it. */

/** MT-979 — admin grant/revoke Nerd Pack addon.
 *
 * Server contract (`POST /admin/users/{uid}/nerd-pack`):
 *
 * * Body: `{ enabled: boolean, until?: string | null }` (ISO 8601 +tz).
 * * 200: `{ has_nerd_pack: boolean, nerd_pack_until: ISO8601 | null }`.
 *
 * The mutation invalidates BOTH the user list query (entitlement column
 * shows on the table) AND any per-user detail query so the page reflects
 * the new state without a full reload. Toast copy is owned by the
 * caller component since the success/failure phrasing is locale-aware
 * (grant vs revoke have different strings).
 */
export type NerdPackToggleResponse = {
  has_nerd_pack: boolean;
  nerd_pack_until: string | null;
};

export function useToggleNerdPack(userId: string) {
  const qc = useQueryClient();
  return useMutation<
    NerdPackToggleResponse,
    Error,
    { enabled: boolean; until?: string | null }
  >({
    mutationFn: (body) =>
      jpost<NerdPackToggleResponse>(`/users/${userId}/nerd-pack`, body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["admin", "users"] }).catch(() => {});
      qc.invalidateQueries({
        queryKey: ["admin", "user", userId],
      }).catch(() => {});
    },
  });
}

export function useSoftDeleteUser(userId: string) {
  const qc = useQueryClient();
  return useMutation<{ status: string; email: string }, Error, void>({
    mutationFn: () => jdelete(`/users/${userId}`),
    onSuccess: (data) => {
      toast.success(`Soft-deleted ${data.email}.`);
      qc.invalidateQueries({ queryKey: ["admin", "users"] }).catch(() => {});
    },
    onError: (e) => toast.error(e.message || "Soft-delete failed."),
  });
}

// ---------------------------------------------------------------------------
// Jobs Browser (MT-806) — admin-only flat view over ``job_listings``
// ---------------------------------------------------------------------------

export type AdminJobRow = {
  id: number;
  uuid: string;
  source: string;
  external_id: string;
  role_title: string;
  company_title: string;
  role_location: string;
  work_type: string;
  job_posting_url: string;
  posting_date: string | null;
  collection_date: string | null;
  application_status: string;
  scored_users: number;
  avg_unified_score: number | null;
  max_unified_score: number | null;
};

export type AdminJobsBrowseResponse = {
  jobs: AdminJobRow[];
  limit: number;
  offset: number;
  has_more: boolean;
  sort: string;
};

export type AdminJobScoreRow = {
  user_id: string;
  email: string;
  plan: string;
  is_admin: boolean;
  unified_score: number | null;
  match_score: number | null;
  user_action: string | null;
  is_archived: boolean;
  score_origin: string | null;
  scored_at: string | null;
  updated_at: string | null;
};

export type AdminJobScoresResponse = {
  job_id: number;
  role_title: string;
  company_title: string;
  scores: AdminJobScoreRow[];
};

export type AdminJobsBrowseFilters = {
  q?: string;
  source?: string;
  workType?: string;
  postedWithin?: "24h" | "7d" | "30d";
  minScore?: number;
  maxScore?: number;
  archived?: boolean;
  sort?: string;
  limit?: number;
  offset?: number;
};

/** Build the snake-cased query string for ``/admin/jobs/browse``.
 *
 * Exported so the MT-806 spec can pin the URL contract without
 * re-copying the same builder in test fixtures (Sonar S4144 dup).
 */
export function buildAdminJobsBrowseQuery(filters: AdminJobsBrowseFilters): string {
  const qs = new URLSearchParams();
  if (filters.q) qs.set("q", filters.q);
  if (filters.source) qs.set("source", filters.source);
  if (filters.workType) qs.set("work_type", filters.workType);
  if (filters.postedWithin) qs.set("posted_within", filters.postedWithin);
  if (filters.minScore != null) qs.set("min_score", String(filters.minScore));
  if (filters.maxScore != null) qs.set("max_score", String(filters.maxScore));
  if (filters.archived != null) qs.set("archived", String(filters.archived));
  qs.set("sort", filters.sort ?? "posting_date_desc");
  qs.set("limit", String(filters.limit ?? 50));
  qs.set("offset", String(filters.offset ?? 0));
  return qs.toString();
}

/** MT-806: paginated ``job_listings`` view + aggregated score stats. */
export function useAdminJobsBrowse(filters: AdminJobsBrowseFilters) {
  const qs = buildAdminJobsBrowseQuery(filters);
  return useQuery<AdminJobsBrowseResponse>({
    queryKey: ["admin", "jobs", "browse", qs],
    queryFn: () => jget<AdminJobsBrowseResponse>(`/jobs/browse?${qs}`),
    staleTime: 30_000,
  });
}

/** MT-806: per-user score breakdown for a single ``job_listings`` row. */
export function useAdminJobScores(jobId: number | null) {
  return useQuery<AdminJobScoresResponse>({
    queryKey: ["admin", "jobs", "scores", jobId],
    queryFn: () => jget<AdminJobScoresResponse>(`/jobs/${jobId}/scores`),
    enabled: jobId != null,
    staleTime: 30_000,
  });
}

// ---------------------------------------------------------------------------
// Invitations
// ---------------------------------------------------------------------------

export type Invitation = {
  /** ``id`` is null for synthetic ``deleted`` rows surfaced from
   * ``admin_audit`` — those rows have no ``pending_invitations`` row
   * to act on, only the email survives. */
  id: string | null;
  email: string;
  status: string;
  requested_at: string;
  referer: string | null;
  ip: string | null;
  user_agent: string | null;
  note: string | null;
};

/** MT-809 — closed set of list filters. ``history`` = rejected ∪ spam
 * ∪ hard-deleted (from ``admin_audit``); ``all`` = every status +
 * deleted. The two composite filters expose a synthetic ``deleted``
 * status the UI renders read-only. */
export type InvitationStatusFilter =
  | "pending"
  | "approved"
  | "rejected"
  | "spam"
  | "revoked"
  | "history"
  | "all";

export type InvitationsResponse = {
  invitations: Invitation[];
  /** MT-809 — server-supplied pagination echo. */
  limit: number;
  offset: number;
};

export function useInvitations(
  status: InvitationStatusFilter = "pending",
  opts: { limit?: number; offset?: number } = {},
) {
  const qs = new URLSearchParams({ status });
  if (opts.limit != null) qs.set("limit", String(opts.limit));
  if (opts.offset != null) qs.set("offset", String(opts.offset));
  return useQuery<InvitationsResponse>({
    queryKey: ["admin", "invitations", status, opts.limit, opts.offset],
    queryFn: () => jget<InvitationsResponse>(`/invitations?${qs}`),
    staleTime: 15_000,
  });
}

export function useApproveInvitation() {
  const qc = useQueryClient();
  return useMutation<
    { status: string; email: string; sent: boolean },
    Error,
    string
  >({
    mutationFn: (id) => jpost(`/invitations/${id}/send`),
    onSuccess: (data) => {
      toast.success(
        data.sent
          ? `Invite sent to ${data.email}.`
          : `Approved ${data.email}; email send failed (will retry).`,
      );
      qc.invalidateQueries({ queryKey: ["admin", "invitations"] }).catch(() => {});
    },
    onError: (e) => toast.error(e.message || "Send invite failed."),
  });
}

export function useBulkApprove() {
  const qc = useQueryClient();
  return useMutation<
    { status: string; count: number },
    Error,
    { email_ids?: string[]; all_pending?: boolean }
  >({
    mutationFn: (body) => jpost(`/invitations/bulk-send`, body),
    onSuccess: (data) => {
      toast.success(`Sent ${data.count} invitation${data.count === 1 ? "" : "s"}.`);
      qc.invalidateQueries({ queryKey: ["admin", "invitations"] }).catch(() => {});
    },
    onError: (e) => toast.error(e.message || "Bulk send failed."),
  });
}

export function useRejectInvitation() {
  const qc = useQueryClient();
  return useMutation<
    { status: string; email: string },
    Error,
    { id: string; reason?: string }
  >({
    mutationFn: ({ id, reason }) =>
      jpost(`/invitations/${id}/reject`, { reason }),
    onSuccess: (data) => {
      toast.success(`Politely declined ${data.email}.`);
      qc.invalidateQueries({ queryKey: ["admin", "invitations"] }).catch(() => {});
    },
    onError: (e) => toast.error(e.message || "Decline failed."),
  });
}

export function useMarkSpam() {
  const qc = useQueryClient();
  return useMutation<{ status: string; email: string }, Error, string>({
    mutationFn: (id) => jpost(`/invitations/${id}/spam`),
    onSuccess: (data) => {
      toast.success(`Marked ${data.email} as spam.`);
      qc.invalidateQueries({ queryKey: ["admin", "invitations"] }).catch(() => {});
    },
    onError: (e) => toast.error(e.message || "Mark spam failed."),
  });
}

export function useRevokeInvitation() {
  const qc = useQueryClient();
  return useMutation<{ status: string; email: string }, Error, string>({
    mutationFn: (id) => jpost(`/invitations/${id}/revoke`),
    onSuccess: (data) => {
      toast.success(`Revoked invitation for ${data.email}.`);
      qc.invalidateQueries({ queryKey: ["admin", "invitations"] }).catch(() => {});
    },
    onError: (e) => toast.error(e.message || "Revoke failed."),
  });
}

export function useDeleteInvitation() {
  const qc = useQueryClient();
  return useMutation<{ status: string; email: string }, Error, string>({
    mutationFn: (id) => jdelete(`/invitations/${id}`),
    onSuccess: (data) => {
      toast.success(`Deleted ${data.email}.`);
      qc.invalidateQueries({ queryKey: ["admin", "invitations"] }).catch(() => {});
    },
    onError: (e) => toast.error(e.message || "Delete failed."),
  });
}

// ---------------------------------------------------------------------------
// MT-808 — admin-driven invite (single + CSV bulk).
// ---------------------------------------------------------------------------
//
// Both surfaces are ultra-admin gated server-side; the UI hides them
// behind the same admin shell so a regular admin who lands here will
// see the usual 403 toast. The single-invite endpoint upserts (so a
// retry after a transient mail failure is safe); the bulk endpoint
// returns a structured per-row error list which the UI renders in a
// collapsible section.

/** Server-side error envelope for admin POSTs that we want to inspect. */
async function jpostJsonAware<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(`${PROXY_PREFIX}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}),
    credentials: "include",
  });
  if (!res.ok) {
    // Try to extract the FastAPI ``detail`` so the operator sees the
    // actual reason ("invalid email shape", "not ultra-admin", …)
    // instead of the generic "request failed (400)".
    let detail: string | null = null;
    try {
      const j = (await res.json()) as { detail?: unknown };
      if (typeof j.detail === "string") detail = j.detail;
    } catch {
      // Body wasn't JSON; fall through to the shaped error.
    }
    if (detail) {
      throw new Error(`admin POST ${path}: ${detail}`);
    }
    throw new Error(_shapeError(`admin POST ${path}`, res.status));
  }
  return (await res.json()) as T;
}

export type InviteLocale = "en" | "ru" | "he";

export type CreateInvitePayload = {
  email: string;
  note?: string | null;
  preferred_locale?: InviteLocale;
  send_now?: boolean;
};

export type CreateInviteResponse = {
  id: string;
  email: string;
  status: "pending" | "approved" | "rejected";
  sent: boolean;
};

/** MT-808 — single-invite mutation. Optimistic prepend handled in the
 * UI; the success toast varies based on ``send_now`` so the operator
 * can tell the difference between "queued" and "magic link out". */
export function useCreateInvite() {
  const qc = useQueryClient();
  return useMutation<CreateInviteResponse, Error, CreateInvitePayload>({
    mutationFn: (payload) =>
      jpostJsonAware<CreateInviteResponse>(`/invitations/invite`, payload),
    onSuccess: (data) => {
      toast.success(
        data.sent
          ? `Invite sent to ${data.email}.`
          : `Invite created for ${data.email}.`,
      );
      qc.invalidateQueries({ queryKey: ["admin", "invitations"] }).catch(() => {});
    },
    onError: (e) => toast.error(e.message || "Invite failed."),
  });
}

export type BulkInviteParams = {
  send_now: boolean;
  preferred_locale: InviteLocale;
};

export type BulkInviteResponse = {
  accepted: number;
  inserted: number;
  already_existed: number;
  sent: number;
  errors: Array<{ row: number; email: string; reason: string }>;
};

/** MT-808 — CSV bulk-invite mutation. The proxy passes the multipart
 * body through unchanged (see ``web/src/app/api/admin/[...path]/route.ts``);
 * the boundary lives in ``content-type`` so we let the browser set it
 * automatically by NOT specifying ``Content-Type`` on the fetch init. */
export function useBulkInvite() {
  const qc = useQueryClient();
  return useMutation<
    BulkInviteResponse,
    Error,
    { file: File; params: BulkInviteParams }
  >({
    mutationFn: async ({ file, params }) => {
      const fd = new FormData();
      fd.append("file", file);
      const qs = new URLSearchParams({
        send_now: String(params.send_now),
        preferred_locale: params.preferred_locale,
      }).toString();
      const res = await fetch(
        `${PROXY_PREFIX}/invitations/bulk-invite?${qs}`,
        {
          method: "POST",
          // Do NOT set Content-Type — letting fetch set it ensures the
          // multipart boundary is correct. Setting it manually breaks
          // the upstream multipart parser.
          body: fd,
          credentials: "include",
        },
      );
      if (!res.ok) {
        let detail: string | null = null;
        try {
          const j = (await res.json()) as { detail?: unknown };
          if (typeof j.detail === "string") detail = j.detail;
        } catch {
          // Non-JSON body; fall through.
        }
        if (res.status === 413) {
          throw new Error(
            detail || "CSV exceeds 1000 rows. Split it and retry.",
          );
        }
        if (res.status === 415) {
          throw new Error(detail || "Upload must be a text/csv file.");
        }
        throw new Error(
          detail || _shapeError(`admin POST /invitations/bulk-invite`, res.status),
        );
      }
      return (await res.json()) as BulkInviteResponse;
    },
    onSuccess: (data) => {
      const tail = data.errors.length
        ? ` (${data.errors.length} row${data.errors.length === 1 ? "" : "s"} skipped)`
        : "";
      toast.success(
        `Bulk invite: ${data.inserted} new, ${data.sent} sent${tail}.`,
      );
      qc.invalidateQueries({ queryKey: ["admin", "invitations"] }).catch(() => {});
    },
    onError: (e) => toast.error(e.message || "Bulk invite failed."),
  });
}

// ---------------------------------------------------------------------------
// MT-809 — Re-invite selected from History.
// ---------------------------------------------------------------------------
//
// History view shows rejected/spam/deleted rows; operator can pick a
// subset and re-issue invites. The backend has nothing new to learn —
// we loop ``POST /admin/invitations/invite`` per email with
// ``send_now=true``. Each call hits the same upsert helper as the
// single-invite form; emails currently in non-pending status get a
// fresh ``pending`` row created (Postgres' partial-unique
// ``WHERE status='pending'`` index does not collide with closed-state
// rows). Failures per row are reported in the result set; toast
// summarises ``N succeeded / M failed``.

export type ReinviteRowOutcome = {
  email: string;
  ok: boolean;
  /** Server-side message when ``ok=false`` — surfaced in the toast. */
  reason?: string;
};

export type ReinviteResult = {
  total: number;
  succeeded: number;
  failed: number;
  outcomes: ReinviteRowOutcome[];
};

/** MT-809 — sequential re-invite loop. We deliberately serialise the
 * calls (one at a time) so a flaky GoTrue does not get a 100-shot
 * burst when the list of selected emails is large; the backend
 * already paces ``bulk-send`` for the same reason. ``send_now=true``
 * mirrors the operator's intent (they are picking from History to
 * actually re-engage these users now). */
export function useReinviteSelected() {
  const qc = useQueryClient();
  return useMutation<
    ReinviteResult,
    Error,
    { emails: string[]; preferred_locale?: InviteLocale }
  >({
    mutationFn: async ({ emails, preferred_locale }) => {
      const outcomes: ReinviteRowOutcome[] = [];
      let succeeded = 0;
      let failed = 0;
      for (const email of emails) {
        try {
          await jpostJsonAware<CreateInviteResponse>(
            `/invitations/invite`,
            {
              email,
              preferred_locale: preferred_locale ?? "en",
              send_now: true,
            },
          );
          outcomes.push({ email, ok: true });
          succeeded += 1;
        } catch (err) {
          const reason = err instanceof Error ? err.message : "unknown";
          outcomes.push({ email, ok: false, reason });
          failed += 1;
        }
      }
      return { total: emails.length, succeeded, failed, outcomes };
    },
    onSuccess: (data) => {
      const tail = data.failed > 0
        ? ` (${data.failed} failed)`
        : "";
      toast.success(
        `Re-invited ${data.succeeded}/${data.total}${tail}.`,
      );
      qc.invalidateQueries({ queryKey: ["admin", "invitations"] }).catch(() => {});
    },
    onError: (e) => toast.error(e.message || "Re-invite batch failed."),
  });
}

// ---------------------------------------------------------------------------
// Plans (MT-40)
// ---------------------------------------------------------------------------

export type PlanRow = {
  price_cents: number;
  queries_max: number | null;
  runs_per_day: number;
  ranked_jobs_per_day: number | null;
  agents: boolean;
  advanced_edit: boolean | string;
  retention_days: number;
  monthly_credit_cents: number;
};

export type PlansResponse = { plans: Record<string, PlanRow> };

export function useAdminPlans() {
  return useQuery<PlansResponse>({
    queryKey: ["admin", "plans"],
    queryFn: () => jget<PlansResponse>(`/plans`),
    staleTime: 30_000,
  });
}

export type PlanUpdatePayload = {
  price_cents: number;
  queries_max: number | null;
  runs_per_day: number;
  ranked_jobs_per_day: number | null;
  agents: boolean;
  advanced_edit: string;
  retention_days: number;
  monthly_credit_cents: number;
};

export function useUpdatePlan() {
  const qc = useQueryClient();
  return useMutation<
    { status: string; slug: string },
    Error,
    { slug: string } & PlanUpdatePayload
  >({
    mutationFn: ({ slug, ...body }) => jput(`/plans/${slug}`, body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["admin", "plans"] }).catch(() => {});
      qc.invalidateQueries({ queryKey: ["admin", "settings"] }).catch(() => {});
    },
  });
}

// ---------------------------------------------------------------------------
// Webhooks
// ---------------------------------------------------------------------------

export type WebhookRow = {
  id: string;
  provider: string;
  event_id: string;
  event_type: string | null;
  received_at: string;
  processed_at: string | null;
  attempts: number;
  last_error: string | null;
};

export function useAdminWebhooks(statusFilter?: string) {
  const qs = new URLSearchParams();
  if (statusFilter) qs.set("status", statusFilter);
  return useQuery<{ events: WebhookRow[] }>({
    queryKey: ["admin", "webhooks", qs.toString()],
    queryFn: () => jget(`/webhooks?${qs}`),
    staleTime: 30_000,
  });
}

export function useWebhookRetry() {
  const qc = useQueryClient();
  return useMutation<{ status: string }, Error, string>({
    mutationFn: (id) => jpost(`/webhooks/${id}/retry`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["admin", "webhooks"] }).catch(() => {});
    },
  });
}

// ---------------------------------------------------------------------------
// Settings (mode toggle)
// ---------------------------------------------------------------------------

export type AdminSettingsResponse = {
  mode: "preflight" | "live";
  ultra_admins: string[];
  plans: Record<string, {
    price_cents: number;
    queries_max: number | null;
    runs_per_day: number;
    ranked_jobs_per_day: number | null;
    agents: boolean;
    advanced_edit: boolean | string;
    retention_days: number;
    monthly_credit_cents: number;
  }>;
};

export function useAdminSettings() {
  return useQuery<AdminSettingsResponse>({
    queryKey: ["admin", "settings"],
    queryFn: () => jget(`/settings`),
    staleTime: 30_000,
  });
}

export function useFlipMode() {
  const qc = useQueryClient();
  return useMutation<
    { status: string; mode: "preflight" | "live" },
    Error,
    "preflight" | "live"
  >({
    mutationFn: (mode) => jpost(`/settings/mode`, { mode }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["admin", "settings"] }).catch(() => {});
    },
  });
}

export function useSelfMagicLink() {
  return useMutation<{ status: string; email: string }, Error, void>({
    mutationFn: () => jpost(`/settings/self-magic-link`),
  });
}

// ---------------------------------------------------------------------------
// Impersonation (MT-43)
// ---------------------------------------------------------------------------

export function useImpersonateUser(userId: string) {
  return useMutation<{ status: string; target: string }, Error, void>({
    mutationFn: () => jpost(`/users/${userId}/impersonate`),
    onSuccess: (data) => toast.success(`Now acting as ${data.target}.`),
    onError: (e) => toast.error(e.message || "Impersonate failed."),
  });
}

export function useClearImpersonation() {
  return useMutation<{ status: string }, Error, void>({
    mutationFn: () => jpost(`/users/impersonate/clear`),
    onSuccess: () => toast.success("Stopped impersonating."),
    onError: (e) => toast.error(e.message || "Clear failed."),
  });
}

// ---------------------------------------------------------------------------
// Monitoring (MT-45)
// ---------------------------------------------------------------------------

export type SurfaceResult = {
  status: "ok" | "warn" | "crit";
  value: string;
  detail: string;
  last_checked: string;
  // MT-OR-LEAK: populated only by the OpenRouter surface — the
  // keys_count / users_with_or_key_count ratio. Used by the panel to
  // render a leak-detection badge.
  keys_to_users_ratio?: number | null;
};

export type MonitoringOverview = {
  db: SurfaceResult;
  redis: SurfaceResult;
  rq: SurfaceResult;
  openrouter: SurfaceResult;
  flows: SurfaceResult;
};

export function useMonitoringOverview() {
  return useQuery<MonitoringOverview>({
    queryKey: ["admin", "monitoring", "overview"],
    queryFn: () => jget<MonitoringOverview>(`/monitoring/overview`),
    staleTime: 0,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
  });
}

// MT-803 — pipeline-activity tile data shape (per-source hourly buckets
// + 24 h totals + last_insert_at). Backed by
// ``GET /admin/monitoring/pipeline-activity``.
export type SourceActivity = {
  source: string;
  last_insert_at: string | null;
  inserts_24h: number;
  /** Dense 48-element vector, oldest hour first. */
  hourly_buckets: number[];
};

export type PipelineActivityResponse = {
  window_hours: number;
  sources: SourceActivity[];
};

export function usePipelineActivity() {
  return useQuery<PipelineActivityResponse>({
    queryKey: ["admin", "monitoring", "pipeline-activity"],
    queryFn: () =>
      jget<PipelineActivityResponse>(`/monitoring/pipeline-activity`),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
  });
}

// ---------------------------------------------------------------------------
// Supervisor activity (MT-800)
// ---------------------------------------------------------------------------
// Reads ``/admin/monitoring/supervisor-activity`` — derived from
// ``maintenance_runs`` heart-beat rows the supervisor writes per
// cycle. Ages climbing past the configured interval (1800s ingest /
// 300s score) is the operator's cue that something is wrong; this
// tile is the first signal we missed for 5 days in production.
//
// Distinct from MT-803's ``/pipeline-activity`` (per-source ingest
// counters). The supervisor heart-beat fires regardless of whether
// any rows actually landed, so the tile catches "supervisor task
// died silently" failures the per-source counter cannot see.

export type SupervisorActivityEntry = {
  proc: "ingest" | "score";
  last_start_at: string | null;
  last_exit_at: string | null;
  time_since_last_start_s: number | null;
  time_since_last_exit_s: number | null;
};

export type SupervisorActivityResponse = {
  procs: SupervisorActivityEntry[];
  generated_at: string;
};

export function useSupervisorActivity() {
  return useQuery<SupervisorActivityResponse>({
    queryKey: ["admin", "monitoring", "supervisor-activity"],
    queryFn: () =>
      jget<SupervisorActivityResponse>(`/monitoring/supervisor-activity`),
    staleTime: 0,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
  });
}

// ---------------------------------------------------------------------------
// Auth monitoring (T-509)
// ---------------------------------------------------------------------------

export type AuthEventRow = {
  auth_trace_id: string;
  started_at: string;
  step_count: number;
  last_event: string | null;
  outcome: string | null;
  final_status: number | null;
  elapsed_ms: number | null;
  email_hash: string;
  ip_masked: string;
  steps: Array<{
    event: string;
    ts: string;
    fields: Record<string, unknown>;
  }>;
};

export type AuthEventsResponse = {
  events: AuthEventRow[];
  total: number;
};

export type AuthOutcomeBucket = { count: number; share: number };

export type AuthSummaryResponse = {
  window_seconds: number;
  by_outcome: Record<string, AuthOutcomeBucket>;
  total: number;
  median_click_time_seconds: number | null;
  median_click_time_window_seconds: number;
};

export type AuthSparklineResponse = {
  buckets: number[];
  bucket_seconds: number;
};

export type AuthAlarmsResponse = {
  state: Record<string, Record<string, number | boolean | null>>;
};

export type AuthReplayResponse = {
  auth_trace_id: string;
  triggered_alarms: string[];
  skipped_alarms: string[];
};

/** Last-50 traces — auto-refresh every 15s while the panel is visible. */
export function useAuthEvents(limit = 50) {
  return useQuery<AuthEventsResponse>({
    queryKey: ["admin", "auth-monitoring", "events", limit],
    queryFn: () =>
      jget<AuthEventsResponse>(`/auth-monitoring/events?limit=${limit}`),
    staleTime: 0,
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });
}

export function useAuthSummary(windowSeconds = 24 * 3600) {
  return useQuery<AuthSummaryResponse>({
    queryKey: ["admin", "auth-monitoring", "summary", windowSeconds],
    queryFn: () =>
      jget<AuthSummaryResponse>(
        `/auth-monitoring/summary?window_seconds=${windowSeconds}`,
      ),
    staleTime: 0,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
  });
}

export function useAuthSparkline() {
  return useQuery<AuthSparklineResponse>({
    queryKey: ["admin", "auth-monitoring", "sparkline"],
    queryFn: () => jget<AuthSparklineResponse>(`/auth-monitoring/sparkline`),
    staleTime: 0,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
  });
}

export function useAuthAlarms() {
  return useQuery<AuthAlarmsResponse>({
    queryKey: ["admin", "auth-monitoring", "alarms"],
    queryFn: () => jget<AuthAlarmsResponse>(`/auth-monitoring/alarms`),
    staleTime: 0,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
  });
}

/** Synthetic "is the auth pipe alive?" smoke check. */
export function useAuthReplay() {
  const qc = useQueryClient();
  return useMutation<AuthReplayResponse, Error, void>({
    mutationFn: () => jpost<AuthReplayResponse>(`/auth-monitoring/replay`),
    onSuccess: (data) => {
      qc.invalidateQueries({
        queryKey: ["admin", "auth-monitoring"],
      }).catch(() => {});
      toast.success(`Synthetic flow fired — trace ${data.auth_trace_id}`);
    },
    onError: (e) =>
      toast.error(e.message || "Replay failed. Try again in a moment."),
  });
}

// ---------------------------------------------------------------------------
// Pricing config (MT-44)
// ---------------------------------------------------------------------------

export type PricingRow = {
  price_cents: number;
  queries_max: number | null;
  runs_per_day: number;
  ranked_jobs_per_day: number | null;
  agents: boolean;
  advanced_edit: boolean | string;
  retention_days: number;
  monthly_credit_cents: number;
  updated_at: string | null;
  updated_by: string | null;
};

export type PricingResponse = { plans: Record<string, PricingRow> };

export function useAdminPricing() {
  return useQuery<PricingResponse>({
    queryKey: ["admin", "pricing"],
    queryFn: () => jget<PricingResponse>(`/pricing`),
    staleTime: 30_000,
  });
}

export type PricingPatch = Partial<{
  price_cents: number;
  queries_max: number | null;
  runs_per_day: number;
  ranked_jobs_per_day: number | null;
  agents: boolean;
  advanced_edit: string;
  retention_days: number;
  monthly_credit_cents: number;
}>;

async function jpatch<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${PROXY_PREFIX}${path}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : "{}",
    credentials: "include",
  });
  if (!res.ok) {
    throw new Error(_shapeError(`admin PATCH ${path}`, res.status));
  }
  return (await res.json()) as T;
}

export function usePatchPricing() {
  const qc = useQueryClient();
  return useMutation<
    { status: string; slug: string },
    Error,
    { slug: string } & PricingPatch
  >({
    mutationFn: ({ slug, ...body }) => jpatch(`/pricing/${slug}`, body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["admin", "pricing"] }).catch(() => {});
      qc.invalidateQueries({ queryKey: ["admin", "plans"] }).catch(() => {});
    },
  });
}

// ---------------------------------------------------------------------------
// Per-user pipeline (MT-951)
// ---------------------------------------------------------------------------
//
// One aggregator GET (counts + tails) + four mutations (scoring drain,
// agent pause / resume / tick / quarantine). Every mutation invalidates
// the pipeline query for the same user so the panel refreshes once the
// click lands.

export type UserPipelineScoringEntry = {
  job_id: number;
  role_title: string | null;
  company_title: string | null;
  unified_score: number | null;
  rationale: string | null;
  scored_at: string | null;
};

export type UserPipelineAgentRun = {
  id: string;
  registry_name: string;
  status: string;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  exit_code: number | null;
};

export type UserPipelineState =
  | "running"
  | "paused"
  | "quarantined"
  | "idle";

export type UserPipelineResponse = {
  user_id: string;
  email: string;
  plan: string;
  is_admin: boolean;
  wallet_balance_cents: number;
  agent: {
    state: UserPipelineState;
    channels_total: number;
    channels_enabled: number;
    channels_quarantined: number;
    quarantined_until: string | null;
    runs: UserPipelineAgentRun[];
  };
  scoring: {
    last_24h: number;
    last_7d: number;
    last_30d: number;
    latest: UserPipelineScoringEntry[];
  };
  ingest: UserPipelineAgentRun[];
};

export function useUserPipeline(userId: string) {
  return useQuery<UserPipelineResponse>({
    queryKey: ["admin", "user-pipeline", userId],
    queryFn: () =>
      jget<UserPipelineResponse>(`/users/${userId}/pipeline`),
    staleTime: 15_000,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
  });
}

export type AgentControlAction = "pause" | "resume" | "tick" | "quarantine";

type AgentControlResult = {
  action: AgentControlAction;
  channels_disabled?: number;
  channels_enabled?: number;
  channels_quarantined?: number;
  cancelled_run_id?: string | null;
  run_id?: string;
  registry_name?: string;
};

export function useAgentControl(userId: string) {
  const qc = useQueryClient();
  return useMutation<
    AgentControlResult,
    Error,
    { action: AgentControlAction; note?: string }
  >({
    mutationFn: ({ action, note }) =>
      jpost<AgentControlResult>(`/users/${userId}/agent/${action}`, { note }),
    onSuccess: (data) => {
      const subject =
        data.action === "tick"
          ? `Tick enqueued (${data.run_id?.slice(0, 8)}…).`
          : data.action === "pause"
            ? `Paused (${data.channels_disabled} channels off).`
            : data.action === "resume"
              ? `Resumed (${data.channels_enabled} channels on).`
              : `Quarantined 24h (${data.channels_quarantined} channels off).`;
      toast.success(subject);
      qc.invalidateQueries({
        queryKey: ["admin", "user-pipeline", userId],
      }).catch(() => {});
    },
    onError: (e) => toast.error(e.message || "Agent action failed."),
  });
}

type ScoringTriggerResult = {
  run_id: string;
  registry_name: string;
  dispatched_at: string;
};

export function useTriggerScoring(userId: string) {
  const qc = useQueryClient();
  return useMutation<ScoringTriggerResult, Error, { note?: string }>({
    mutationFn: ({ note } = {}) =>
      jpost<ScoringTriggerResult>(`/users/${userId}/scoring/trigger`, {
        note,
      }),
    onSuccess: (data) => {
      toast.success(
        `Scoring drain enqueued (${data.run_id.slice(0, 8)}…).`,
      );
      qc.invalidateQueries({
        queryKey: ["admin", "user-pipeline", userId],
      }).catch(() => {});
    },
    onError: (e) => toast.error(e.message || "Scoring trigger failed."),
  });
}
