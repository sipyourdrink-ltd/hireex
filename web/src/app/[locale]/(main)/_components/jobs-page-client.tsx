"use client";

import { keepPreviousData, useIsFetching, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { ColumnDef, SortingState } from "@tanstack/react-table";
import type { SyntheticEvent } from "react";
import { Inbox, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import { EmptyState } from "@/components/empty-state";
import { tierForScore } from "@/components/hireex/tier-ring";
import { BulkActionBar } from "@/components/jobs/bulk-action-bar";
import { DupBadge } from "@/components/jobs/dup-badge";
import { JobCardList } from "@/components/jobs/job-card-list";
import { JobDrawer } from "@/components/jobs/job-drawer";
import { JobsSummaryRow } from "@/components/jobs/jobs-summary-row";
import { JobsToolbar } from "@/components/jobs/jobs-toolbar";
import { PaginationControls } from "@/components/jobs/pagination-controls";
import { ScoreBadge } from "@/components/jobs/score-badge";
import { SelectAllBanner } from "@/components/jobs/select-all-banner";
import { UserActionBadge } from "@/components/jobs/user-action-badge";
import { HiringFunnel } from "@/components/stats/hiring-funnel";
import { DataTable } from "@/components/ui/data-table";
import { useCelebration } from "@/hooks/use-celebration";
import { useCommandPalette, type BulkMarkTarget } from "@/hooks/use-command-palette";
import { FOCUS_SEARCH_EVENT } from "@/hooks/use-global-nav-shortcuts";
import {
  jobsFiltersToApiParams,
  jobsFiltersToStatsParams,
  useJobsFilters,
} from "@/hooks/use-jobs-filters";
import { useTableKeyboardNav } from "@/hooks/use-table-keyboard-nav";
import { track } from "@/lib/analytics";
import {
  archiveJob,
  blacklistCompany,
  bulkArchive,
  bulkMarkAction,
  getJob,
  getJobFacets,
  getProcs,
  listJobs,
  markAction,
  rescore,
  unarchiveJob,
  type Job,
  type JobAction,
  type JobListResponse,
} from "@/lib/api";
import type { ActionPill, WorkType } from "@/hooks/use-jobs-filters";

// Persist the /jobs Stats disclosure across reloads. Keyed per-route so
// the Applied/Skipped pages don't share this flag with /jobs.
const STATS_OPEN_STORAGE_KEY = "hireex:jobs:stats-open";

// A row is considered "acted-on" once the user has triaged it (applied /
// skipped / interview / offer). "next" is deliberately excluded: it's the
// active queue, not a settled verdict. We use this both to grey the row
// body (via rowClassName) and to strike through the role-title cell.
function isRowActedOn(job: Job): boolean {
  return Boolean(job.user_action) && job.user_action !== "next";
}

// Shared Intl.RelativeTimeFormat instance. Reused so every row doesn't
// re-instantiate the formatter (Chrome measured the ctor at ~0.3ms — cheap
// but not free across hundreds of cells per render).
const RTF = new Intl.RelativeTimeFormat(undefined, { style: "short", numeric: "auto" });

/** Short "3d ago" / "2h ago" / "just now" / "—" formatter for the Posted
 *  and Collected columns. Picks the biggest unit that yields a |value| ≥ 1
 *  so a 90-minute-old row reads "1h ago" rather than "90m ago". */
function formatRelativeShort(iso: string | null | undefined): string {
  if (!iso) return "—";
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return "—";
  const seconds = (t - Date.now()) / 1000;
  const abs = Math.abs(seconds);
  if (abs < 60) return RTF.format(Math.round(seconds), "second");
  if (abs < 3600) return RTF.format(Math.round(seconds / 60), "minute");
  if (abs < 86400) return RTF.format(Math.round(seconds / 3600), "hour");
  if (abs < 86400 * 30) return RTF.format(Math.round(seconds / 86400), "day");
  if (abs < 86400 * 365) return RTF.format(Math.round(seconds / (86400 * 30)), "month");
  return RTF.format(Math.round(seconds / (86400 * 365)), "year");
}

function buildColumns(
  justChangedId: number | null,
  onOpenDup: (id: number) => void,
  showRawScores: boolean,
): ColumnDef<Job>[] {
  return [
    {
      accessorKey: "final_score",
      header: "Score",
      // The big number in this cell matches whatever is driving ranking:
      // `final_score_adjusted` (raw + freshness bonus/penalty) by
      // default, or the raw `unified_score` when the Raw-score toggle
      // is on. That way the number the user sees IS the number that
      // governs the order — regardless of which column they sorted by.
      // The raw stored score + the bonus delta remain available:
      //   • a small ±X.X suffix under the badge shows the delta, so
      //     "76 (+4.4)" and "74 (−5.7)" are transparent about why two
      //     rows with the same stored score no longer tie.
      //   • the ScoreBadge's hover-card keeps the raw unified_score +
      //     axis breakdown (score-badge.tsx already renders both).
      cell: ({ row }) => {
        const raw = row.original.final_score;
        const adj = row.original.final_score_adjusted;
        const fb = row.original.freshness_bonus;
        const displayed = showRawScores ? raw : adj ?? raw;
        const show = fb != null && Math.abs(fb) > 0.5 && !showRawScores;
        return (
          <span className="inline-flex items-center gap-1">
            <ScoreBadge score={displayed} job={row.original} />
            {show && (
              <span
                className={
                  fb! > 0
                    ? "text-[10px] tabular-nums text-emerald-600 dark:text-emerald-400"
                    : "text-[10px] tabular-nums text-rose-600 dark:text-rose-400"
                }
                title={
                  fb! > 0
                    ? `Freshness bonus +${fb!.toFixed(1)} (stored ${raw?.toFixed(0) ?? "—"})`
                    : `Staleness penalty ${fb!.toFixed(1)} · stored ${raw?.toFixed(0) ?? "—"}`
                }
              >
                {fb! > 0 ? "+" : ""}
                {fb!.toFixed(1)}
              </span>
            )}
          </span>
        );
      },
    },
    {
      accessorKey: "role_title",
      header: "Title",
      cell: ({ row }) => (
        <span className={isRowActedOn(row.original) ? "line-through" : undefined}>
          {row.original.role_title}
        </span>
      ),
    },
    { accessorKey: "company_title", header: "Company" },
    { accessorKey: "role_location", header: "Location" },
    { accessorKey: "work_type", header: "Mode" },
    { accessorKey: "salary", header: "Salary" },
    { accessorKey: "role_fit", header: "Role" },
    { accessorKey: "stack_match", header: "Stack" },
    { accessorKey: "ai_depth", header: "AI" },
    { accessorKey: "salary_potential", header: "$" },
    {
      accessorKey: "user_action",
      header: "Action",
      cell: ({ row }) => (
        <UserActionBadge
          action={row.original.user_action}
          justChanged={row.original.id === justChangedId}
        />
      ),
    },
    // Optional Source column (hidden by default; users flip it on
    // from the Columns menu). Shows the registered provider token in
    // a small muted pill so the operator can tell at a glance which
    // feed surfaced a row when triaging across multiple sources.
    {
      accessorKey: "source",
      header: "Source",
      cell: ({ row }) =>
        row.original.source ? (
          <span className="rounded-full border border-border bg-muted/40 px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
            {row.original.source}
          </span>
        ) : null,
    },
    // Optional semantic-dedup column (T-414). Hidden by default via
    // ``defaultColumnVisibility`` on <DataTable>; users flip it on
    // from the Columns menu. Cell stays blank for rows that aren't
    // flagged as duplicates so the column reads as sparse telemetry.
    {
      accessorKey: "duplicate_of",
      header: "Dup",
      enableSorting: false,
      cell: ({ row }) =>
        row.original.duplicate_of ? (
          <DupBadge job={row.original} onOpen={onOpenDup} />
        ) : null,
    },
    // Posting and collection timestamps — both optional columns, hidden
    // by default. The pair is orthogonal: `posting_date` is what the
    // source feed reports, while `collection_date` is when our ingest
    // pipeline first saw the row. Operators flip these on to debug a
    // "why did that appear today?" question without opening the drawer.
    {
      accessorKey: "posting_date",
      header: "Posted",
      cell: ({ row }) => (
        <span
          className="text-xs tabular-nums text-muted-foreground"
          title={row.original.posting_date ?? undefined}
        >
          {formatRelativeShort(row.original.posting_date)}
        </span>
      ),
    },
    {
      accessorKey: "collection_date",
      header: "Collected",
      cell: ({ row }) => (
        <span
          className="text-xs tabular-nums text-muted-foreground"
          title={row.original.collection_date ?? undefined}
        >
          {formatRelativeShort(row.original.collection_date)}
        </span>
      ),
    },
  ];
}

interface JobsPageClientProps {
  /** When set, the page behaves as a read-locked triage surface: the
   *  action filter is forced to this value (e.g. ``/applied`` forces
   *  ``action="applied"``), the action-pills row is hidden, and the
   *  default sort favours the matching timestamp so newest-triaged
   *  rows show first. All other filters (search, score range, country,
   *  source, posting date, company) stay user-editable — every slicer
   *  is available exactly as on ``/``. */
  lockAction?: "applied" | "skipped" | "next" | "interview" | "offer" | "rejected" | "archived";
  /** Page heading; defaults to "Jobs". */
  title?: string;
}

export function JobsPageClient({ lockAction, title = "Jobs" }: JobsPageClientProps = {}) {
  const qc = useQueryClient();
  const [selected, setSelected] = useState<Job | null>(null);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  // "Select all matching filters" flag. When true, bulk mutations should
  // ideally send `{ matchAll: true, filters: apiParams }` to the backend so
  // the server can fan out over all matching rows rather than the visible
  // page. The backend endpoints don't support that payload yet — until
  // they do, we fall back to the ids-based path and leave the escalation
  // as a UX promise (the banner still renders so users can discover it).
  const [selectAllMatching, setSelectAllMatching] = useState(false);
  // MT-106 / MT-309 — peak-moment cosmetics (badge pulse on apply /
  // offer + sparkle burst on offer + soft haptic on commit) live in a
  // shared hook so /triage and /history (Applied / Skipped / Rejected
  // / Archived) render the same retention loop without duplicating
  // the setTimeout bookkeeping. ``OfferBurst`` is the sparkle overlay
  // component the hook returns for the caller to render.
  const {
    justChangedId,
    offerBurst,
    fire: celebrate,
    OfferBurst,
  } = useCelebration();
  // Mirror of ``table.getRowModel().rows.map(r => r.original)`` updated by
  // <DataTable onVisibleRowsChange>. The drawer's auto-advance navigates
  // *this* list so j/k + action-advance respect the sort / filters /
  // visibility the user actually sees, not the upstream API queue.
  const [tableRows, setTableRows] = useState<Job[]>([]);
  const setPaletteSelection = useCommandPalette((s) => s.setSelection);
  const clearPaletteSelection = useCommandPalette((s) => s.clearSelection);
  const setJobsContext = useCommandPalette((s) => s.setJobsContext);
  const filters = useJobsFilters();
  const searchInputRef = useRef<HTMLInputElement | null>(null);

  // Lock the action filter to the route's committed slice. Fires once
  // on mount + every time the underlying param is tampered with (e.g.
  // pasting a URL, back/forward). Keeps `/applied` always at `applied`,
  // `/archived` at the archived bucket, etc. All OTHER filters remain
  // user-editable.
  //
  // MT-107: depend on ``filters.action`` + ``filters.setAction`` only —
  // the full ``filters`` object is recreated each render (the hook
  // returns a fresh ``{ ...state, ...setters }`` envelope), so listing
  // it here re-fired the effect on every keystroke / URL flicker and
  // raced the back-button URL rehydrate, occasionally clobbering the
  // user's score range as the `setAction` write went through.
  useEffect(() => {
    if (!lockAction) return;
    const want = lockAction === "archived" ? "archived" : lockAction;
    if (filters.action !== want) filters.setAction(want);
  }, [lockAction, filters.action, filters.setAction]);

  // Helpers that keep the ?job=<id> URL param in lock-step with the drawer
  // state. openJob() pushes the id into the URL; closeJob() strips it.
  // Both update local state synchronously so the drawer mounts / unmounts
  // immediately — the URL write via router.replace is best-effort.
  const openJob = useCallback(
    (job: Job) => {
      setSelected(job);
      if (filters.job !== job.id) filters.setJob(job.id);
    },
    [filters],
  );
  const closeJob = useCallback(() => {
    setSelected(null);
    if (filters.job != null) filters.setJob(null);
  }, [filters]);

  // Translate the `sort` URL token (`-final_score`, `salary_max`, ...) into
  // TanStack Table's SortingState and back again. Single-column sort only.
  const sortingState: SortingState = useMemo(() => {
    if (!filters.sort) return [];
    const desc = filters.sort.startsWith("-");
    const id = desc ? filters.sort.slice(1) : filters.sort;
    return [{ id, desc }];
  }, [filters.sort]);
  const handleSortingChange = (
    updater: SortingState | ((prev: SortingState) => SortingState),
  ) => {
    const next = typeof updater === "function" ? updater(sortingState) : updater;
    if (next.length === 0) {
      filters.setSort("-final_score");
      return;
    }
    const first = next[0];
    filters.setSort(first.desc ? `-${first.id}` : first.id);
  };

  // Project the hook into the shape `listJobs` consumes. TanStack Query
  // hashes the queryKey structurally so identity stability doesn't matter
  // here; readability does.
  //
  // When the page locks onto a terminal user_action (applied / skipped /
  // next / interview / offer / rejected), the user expects ALL rows with
  // that action — including ones that have also been archived after the
  // fact. The backend defaults to hiding archived rows; flip
  // ``include_archived`` on for the locked-action pages so an
  // "archived + rejected" row still appears under /rejected. The
  // ``/archived`` page keeps its own behaviour (is_archived=true) and is
  // skipped here.
  const apiParams = useMemo(() => {
    const base = jobsFiltersToApiParams(filters);
    if (lockAction && lockAction !== "archived") {
      return { ...base, include_archived: true };
    }
    return base;
  }, [filters, lockAction]);

  const { data, isLoading, isFetching, isError, error } = useQuery({
    queryKey: ["jobs", apiParams],
    queryFn: () => listJobs(apiParams),
    placeholderData: keepPreviousData,
    // Background refresh so newly-scored rows appear without manual reload.
    // Visibility API short-circuits when the tab is hidden to avoid burning
    // quota on an invisible dashboard.
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
  });

  // Open the referenced "canonical" job when a DupBadge is clicked.
  // Fast path: the row is already on the current page → reuse it
  // directly. Slow path: fetch it by id and open the drawer. Either
  // way ``openJob`` keeps the ?job=<id> URL param in lock-step.
  const openDup = useCallback(
    (id: number) => {
      const cached = (data?.items ?? []).find((j) => j.id === id);
      if (cached) {
        openJob(cached);
        return;
      }
      getJob(id)
        .then((job) => openJob(job))
        .catch((err: unknown) =>
          toast.error(err instanceof Error ? err.message : "Failed to open job"),
        );
    },
    [data, openJob],
  );

  const columns = useMemo(
    () => buildColumns(justChangedId, openDup, filters.show_raw_scores),
    [justChangedId, openDup, filters.show_raw_scores],
  );

  // Optional facets — server may 404 until the backend endpoint lands; the
  // helper swallows 404 so the UI simply omits the counts in that case.
  const { data: facets } = useQuery({
    queryKey: ["jobs", "facets"],
    queryFn: () => getJobFacets(),
    staleTime: 60_000,
  });
  const actionCounts = useMemo<Partial<Record<ActionPill, number>>>(() => {
    const rows = facets?.action ?? [];
    const out: Partial<Record<ActionPill, number>> = {};
    for (const { value, count } of rows) {
      if (value === "none" || value === "null") out.open = count;
      else if (value === "all") out.all = count;
      else if (value === "archived") out.archived = count;
      else {
        const key = value as ActionPill;
        out[key] = count;
      }
    }
    return out;
  }, [facets]);
  const workTypeCounts = useMemo<Partial<Record<WorkType, number>>>(() => {
    const rows = facets?.work_type ?? [];
    const out: Partial<Record<WorkType, number>> = {};
    for (const { value, count } of rows) {
      const normalized = value.toUpperCase() as WorkType;
      if (
        normalized === "REMOTE" ||
        normalized === "HYBRID" ||
        normalized === "ONSITE" ||
        normalized === "UNKNOWN"
      ) {
        out[normalized] = count;
      }
    }
    return out;
  }, [facets]);
  const { data: procs } = useQuery({
    queryKey: ["procs"],
    queryFn: getProcs,
    refetchInterval: 5000,
  });
  const ingestRunning = procs?.some((p) => p.name === "ingest" && p.state === "running") ?? false;
  const scoreRunning = procs?.some((p) => p.name === "score" && p.state === "running") ?? false;
  // Server handles the `q` search via ILIKE on role_title/company_title —
  // we render whatever the API gives us. The old client-side
  // `.filter()` fallback flashed "No jobs match your filters" the moment
  // the user typed any character, because it shrank the current page
  // faster than the refetch with the new `q` could land.
  const items = data?.items ?? [];
  // Gate showEmpty on the query being truly settled: `isLoading` covers
  // first paint, `isFetching` covers the background refetch that fires
  // while the user types into the search box. Without the `isFetching`
  // guard, the keptPreviousData list was clipped to 0 mid-typing and
  // the empty-state flashed on every keystroke.
  const showEmpty =
    !isLoading && !isFetching && !isError && items.length === 0;

  // Optimistic action mutation. onMutate snapshots every ["jobs", ...] cache
  // entry, then patches the target row's user_action in-place so the UI
  // responds instantly. onError restores from the snapshot; onSettled
  // invalidates to let the server reconcile.
  type MarkArgs = { id: number; action: JobAction; silent?: boolean };
  const mark = useMutation({
    mutationFn: ({ id, action }: MarkArgs) => markAction(id, action),
    onMutate: async ({ id, action }) => {
      await qc.cancelQueries({ queryKey: ["jobs"] });
      const snapshots = qc.getQueriesData<JobListResponse>({ queryKey: ["jobs"] });
      // Remember each row's previous action so Undo can restore it precisely
      // (a row marked "next" yesterday + "applied" today should undo back to
      // "next", not to null).
      const prevActions = new Map<number, JobAction | null>();
      for (const [key, value] of snapshots) {
        // ``["jobs"]`` matches sibling keys too (``["jobs", "facets"]``,
        // ``["jobs", "stats", …]``) whose shape is *not* JobListResponse —
        // the generic cast lies. Skip anything without an ``items`` array.
        if (!value || !Array.isArray(value.items)) continue;
        const next: JobListResponse = {
          ...value,
          items: value.items.map((row) => {
            if (row.id !== id) return row;
            if (!prevActions.has(id)) prevActions.set(id, row.user_action ?? null);
            return { ...row, user_action: action, user_action_ts: new Date().toISOString() };
          }),
        };
        qc.setQueryData(key, next);
      }
      return { snapshots, prevActions };
    },
    onError: (err, _args, ctx) => {
      for (const [key, value] of ctx?.snapshots ?? []) qc.setQueryData(key, value);
      toast.error(err instanceof Error ? err.message : "Failed");
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["jobs"] });
      // MT-102 — every mark consumes the user's daily ranked-jobs window
      // server-side. Refresh the auth cache so CapHitStrip reflects the
      // new ``caps_remaining`` figure within the next round-trip rather
      // than dwelling on a stale snapshot until the next focus event.
      qc.invalidateQueries({ queryKey: ["auth", "me"] });
      qc.invalidateQueries({ queryKey: ["auth", "session"] });
    },
    onSuccess: (_d, args, ctx) => {
      if (args.silent) return;
      const prev = ctx?.prevActions.get(args.id) ?? null;
      // MT-106 / MT-309 — single source of truth for peak-moment cues
      // (pulse + sparkle + haptic) so /triage and /history stay in
      // lock-step without duplicating the setTimeout bookkeeping.
      celebrate(args.id, args.action);
      toast.success(`Marked ${args.action}`, {
        // 2500ms (was 5000ms) — the toast was crowding the table too
        // long; Undo window shortened accordingly. Destructive flows
        // (archive / unarchive) keep the 5s budget at their call sites
        // since there the toast IS the escape hatch.
        duration: 2500,
        action: {
          label: "Undo",
          onClick: () => {
            if (prev == null) {
              // Reverting to "no action" needs backend support; fall back to
              // re-asserting the current value so the user gets a no-op with
              // a clear toast.
              toast.info("Undo to 'none' requires backend support");
              return;
            }
            mark.mutate({ id: args.id, action: prev, silent: true });
          },
        },
      });
    },
  });

  const rescoreM = useMutation({
    mutationFn: (ids: number[]) => rescore(ids),
    onSuccess: (_, ids) => {
      // MT-109 — funnel attribution. Bulk path; the palette has its
      // own emit at the call-site.
      track({ name: "rescore_request", props: { ids, source: "bulk" } });
      toast.success(`Queued rescore of ${ids.length} jobs`);
      qc.invalidateQueries({ queryKey: ["jobs"] });
      // MT-105 — ``/rescore`` is async; the immediate invalidate above
      // only refreshes the queued state. Schedule follow-up cascades
      // at +6 s and +20 s so the new scores land without a manual
      // refresh. Mirrors the triage cascade so /history shares it.
      window.setTimeout(() => {
        qc.invalidateQueries({ queryKey: ["jobs"] });
      }, 6_000);
      window.setTimeout(() => {
        qc.invalidateQueries({ queryKey: ["jobs"] });
      }, 20_000);
    },
    onError: (err: unknown) => toast.error(err instanceof Error ? err.message : "Failed"),
  });

  // Optimistic single-row archive. Removes the row from every ["jobs", ...]
  // cache entry immediately so it disappears from the non-archived list;
  // rollback on error. Toast exposes an Undo that re-adds it via
  // /jobs/{id}/unarchive.
  const archiveM = useMutation({
    mutationFn: (id: number) => archiveJob(id),
    onMutate: async (id) => {
      await qc.cancelQueries({ queryKey: ["jobs"] });
      const snapshots = qc.getQueriesData<JobListResponse>({ queryKey: ["jobs"] });
      for (const [key, value] of snapshots) {
        if (!value || !Array.isArray(value.items)) continue;
        qc.setQueryData(key, {
          ...value,
          items: value.items.filter((row) => row.id !== id),
          total: Math.max(0, value.total - 1),
        });
      }
      return { snapshots };
    },
    onError: (err, _id, ctx) => {
      for (const [key, value] of ctx?.snapshots ?? []) qc.setQueryData(key, value);
      toast.error(err instanceof Error ? err.message : "Archive failed");
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["jobs"] });
      // MT-102 — archive consumes a daily action server-side; refresh
      // the cap counter so CapHitStrip reflects it.
      qc.invalidateQueries({ queryKey: ["auth", "me"] });
      qc.invalidateQueries({ queryKey: ["auth", "session"] });
    },
    onSuccess: (_data, id) => {
      toast.success("Archived", {
        duration: 5000,
        action: {
          label: "Undo",
          onClick: () => {
            unarchiveJob(id)
              .then(() => {
                toast.success("Unarchived");
                qc.invalidateQueries({ queryKey: ["jobs"] });
              })
              .catch((err: unknown) =>
                toast.error(err instanceof Error ? err.message : "Unarchive failed"),
              );
          },
        },
      });
    },
  });

  // Blacklist-company: append to `[filters].company_blacklist` in
  // settings.toml AND retroactively archive every existing row from that
  // company. Next ingest cycle re-reads the file, so the effect is
  // immediate on both the open queue and future fetches.
  //
  // The toast carries a 10-second Undo that unarchives every row this
  // call flipped — captured client-side via ``onMutate`` because the
  // server only returns the row count, not the ids. The settings.toml
  // entry stays put until the user clears it from /settings; this is
  // documented in the toast copy so the operator knows the next ingest
  // will still skip the company.
  const blacklistM = useMutation({
    mutationFn: (id: number) => blacklistCompany(id),
    onMutate: async (id) => {
      const target = qc
        .getQueriesData<JobListResponse>({ queryKey: ["jobs"] })
        .flatMap(([, value]) => (value?.items ?? []))
        .find((row) => row.id === id);
      const company = target?.company_title?.trim() ?? "";
      const norm = company.toLowerCase();
      const affectedIds = norm
        ? Array.from(
            new Set(
              qc
                .getQueriesData<JobListResponse>({ queryKey: ["jobs"] })
                .flatMap(([, value]) => value?.items ?? [])
                .filter(
                  (row) =>
                    !row.is_archived &&
                    (row.company_title ?? "").trim().toLowerCase() === norm,
                )
                .map((row) => row.id),
            ),
          )
        : [];
      return { affectedIds };
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Blacklist failed"),
    onSuccess: (r, _id, ctx) => {
      qc.invalidateQueries({ queryKey: ["jobs"] });
      const undoIds = ctx?.affectedIds ?? [];
      const headline = r.added_to_blacklist
        ? `Blocked ${r.company} · archived ${r.archived_rows}`
        : `${r.company} already blocked · archived ${r.archived_rows}`;
      toast.success(headline, {
        // 10-second Undo window per the redesign audit. Long enough to
        // catch the "wrong row" mistake; short enough that the toast
        // doesn't crowd the bulk bar.
        duration: 10_000,
        description:
          undoIds.length > 0
            ? `Undo restores ${undoIds.length} row(s). Remove the company from /settings to re-enable ingest.`
            : "Remove the company from /settings to re-enable ingest.",
        action:
          undoIds.length > 0
            ? {
                label: "Undo",
                onClick: () => {
                  Promise.all(undoIds.map((rowId) => unarchiveJob(rowId)))
                    .then(() => {
                      toast.success(`Restored ${undoIds.length} row(s)`);
                      qc.invalidateQueries({ queryKey: ["jobs"] });
                    })
                    .catch((err: unknown) =>
                      toast.error(
                        err instanceof Error ? err.message : "Undo failed",
                      ),
                    );
                },
              }
            : undefined,
      });
    },
  });

  const bulkArchiveM = useMutation({
    mutationFn: (ids: number[]) => bulkArchive(ids),
    onSuccess: (r, ids) => {
      qc.invalidateQueries({ queryKey: ["jobs"] });
      // MT-102 — bulk archive also debits the daily action wallet;
      // refresh the auth cache so CapHitStrip reflects it.
      qc.invalidateQueries({ queryKey: ["auth", "me"] });
      qc.invalidateQueries({ queryKey: ["auth", "session"] });
      toast.success(`Archived ${r.accepted}`, {
        duration: 5000,
        action: {
          label: "Undo",
          onClick: () => {
            Promise.all(ids.map((id) => unarchiveJob(id)))
              .then(() => {
                toast.success(`Unarchived ${ids.length}`);
                qc.invalidateQueries({ queryKey: ["jobs"] });
              })
              .catch((err: unknown) =>
                toast.error(err instanceof Error ? err.message : "Unarchive failed"),
              );
          },
        },
      });
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Archive failed"),
  });

  // Publish selection + handler into the command-palette store so ⌘K →
  // "Rescore selected" operates on the rows selected in this table.
  useEffect(() => {
    setPaletteSelection(selectedIds, (ids) => rescoreM.mutate(ids));
    return () => clearPaletteSelection();
  }, [selectedIds, rescoreM, setPaletteSelection, clearPaletteSelection]);

  // Keep the drawer state in sync with the ?job=<id> URL param. On mount,
  // a pasted URL opens the drawer for that row. On browser back/forward,
  // the param re-hydrates. We only match against the rows the current
  // page has already fetched — if the id isn't visible under the active
  // filters we silently drop the param rather than show a "ghost" drawer.
  useEffect(() => {
    if (filters.job == null) {
      if (selected != null) setSelected(null);
      return;
    }
    if (selected?.id === filters.job) return;
    const match = items.find((j) => j.id === filters.job);
    if (match) {
      setSelected(match);
    } else if (selected != null) {
      setSelected(null);
    }
    // Depend on the id, not on the whole filters / items array, so an
    // unrelated re-render of `items` doesn't reopen the drawer.
  }, [filters.job, items, selected]);

  // MT-109 — emit drawer_open exactly once per logical open. Keyed on
  // the selected row id so URL rehydration / back-forward navigation
  // doesn't double-count. ``url_param`` distinguishes a deep-link from
  // a row click for the funnel chart.
  const lastOpenedRef = useRef<number | null>(null);
  useEffect(() => {
    if (selected == null) {
      lastOpenedRef.current = null;
      return;
    }
    if (lastOpenedRef.current === selected.id) return;
    lastOpenedRef.current = selected.id;
    track({
      name: "drawer_open",
      props: {
        jobId: selected.id,
        openedFrom: filters.job === selected.id ? "url_param" : "row_click",
      },
    });
  }, [selected, filters.job]);

  // Handler for palette bulk-mark actions. Fans out to bulkMarkAction or
  // the archive mutation depending on the target. The archive path keeps
  // the optimistic-remove + Undo UX from the mutation above.
  const markSelectionFromPalette = (target: BulkMarkTarget) => {
    if (selectedIds.length === 0) return;
    if (target === "archived") {
      bulkArchiveM.mutate(selectedIds);
      return;
    }
    bulkMarkAction(selectedIds, target)
      .then((r) => {
        toast.success(`Marked ${r.accepted} ${target}`);
        qc.invalidateQueries({ queryKey: ["jobs"] });
      })
      .catch((err: unknown) =>
        toast.error(err instanceof Error ? err.message : "Bulk mark failed"),
      );
  };

  // Resets selection state in one place so both the bar's Clear button
  // and the banner's dismiss share the same teardown (ids + matchAll).
  const clearSelection = useCallback(() => {
    setSelectedIds([]);
    setSelectAllMatching(false);
  }, []);

  // Handler for the sticky bulk-action bar. Mirrors the palette wiring
  // but reads `selectAllMatching` so a future backend can swap the ids
  // payload for a filters one. Today the server doesn't accept
  // `{ matchAll, filters }`, so we fall back to the visible ids and keep
  // a TODO for the cutover.
  const applyBulkAction = useCallback(
    (action: JobAction) => {
      if (selectedIds.length === 0) return;
      // MT-109 — bulk Apply / Skip are first-class funnel events. Emit
      // one event per selected id so analytics can segment by source.
      // Score / tier are unknown at the bulk-bar layer; emit zeros so
      // the schema stays stable and consumers can ignore the score
      // axis when source === "bulk".
      if (action === "applied") {
        for (const id of selectedIds) {
          track({
            name: "apply_click",
            props: { source: "bulk", jobId: id, score: 0, tier: "next" },
          });
        }
      } else if (action === "skipped") {
        for (const id of selectedIds) {
          track({
            name: "skip_click",
            props: { source: "bulk", jobId: id, score: 0 },
          });
        }
      }
      // TODO(backend): once /jobs/bulk/action accepts `{ matchAll: true,
      // filters }`, branch on `selectAllMatching` here instead of always
      // sending ids.
      bulkMarkAction(selectedIds, action)
        .then((r) => {
          toast.success(`Marked ${r.accepted} ${action}`);
          qc.invalidateQueries({ queryKey: ["jobs"] });
          // MT-102 — bulk mark debits the daily action wallet; refresh
          // the auth cache so CapHitStrip reflects it.
          qc.invalidateQueries({ queryKey: ["auth", "me"] });
          qc.invalidateQueries({ queryKey: ["auth", "session"] });
        })
        .catch((err: unknown) =>
          toast.error(err instanceof Error ? err.message : "Bulk mark failed"),
        );
    },
    // bulkMarkAction is a module import so it's stable; qc is stable too.
    [selectedIds, qc],
  );

  // Bridge /jobs-scoped palette actions (mark selection, clear filters, toggles,
  // focus search). Cleared on unmount so the palette disables those items on
  // other routes.
  useEffect(() => {
    setJobsContext({
      markSelection: markSelectionFromPalette,
      clearFilters: () => filters.reset(),
      toggleRemoteOnly: () => filters.setRemoteOnly(!filters.remote_only),
      toggleIncludeArchived: () =>
        filters.setIsArchived(filters.is_archived === true ? null : true),
      focusSearch: () => searchInputRef.current?.focus(),
    });
    return () => setJobsContext(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- filters/handlers are read via closure each call
  }, [
    filters.remote_only,
    filters.is_archived,
    selectedIds,
    setJobsContext,
  ]);

  // Subscribe to the global `.` shortcut so vim-style `focus search` works on
  // this route. The CustomEvent is dispatched from useGlobalNavShortcuts.
  useEffect(() => {
    const onFocusSearch = () => searchInputRef.current?.focus();
    window.addEventListener(FOCUS_SEARCH_EVENT, onFocusSearch);
    return () => window.removeEventListener(FOCUS_SEARCH_EVENT, onFocusSearch);
  }, []);

  // MT-109 — single funnel-emit point for the row-action vocabulary
  // (Apply / Skip). Wraps ``track()`` so context-menu, card-list
  // actions, and the keyboard onShortcut path emit a uniform event
  // shape. ``score`` and ``tier`` are computed from the row so the
  // event carries the conversion-relevant axes for A/B slicing.
  const trackRowAction = useCallback(
    (
      job: Job,
      action: JobAction,
      source: "row" | "context_menu" | "card",
    ) => {
      if (action === "applied") {
        const score = Math.round(job.match_score ?? 0);
        const tier = tierForScore(score);
        track({
          name: "apply_click",
          props: { source, jobId: job.id, score, tier },
        });
      } else if (action === "skipped") {
        track({
          name: "skip_click",
          props: { source, jobId: job.id, score: Math.round(job.match_score ?? 0) },
        });
      }
    },
    [],
  );

  const SHORTCUT_TO_ACTION: Record<string, JobAction> = {
    a: "applied",
    s: "skipped",
    n: "next",
    i: "interview",
    o: "offer",
    r: "rejected",
  };

  const { activeIndex } = useTableKeyboardNav<Job>({
    items,
    onActivate: (job) => openJob(job),
    onEscape: () => closeJob(),
    shortcutKeys: ["a", "s", "n", "i", "o", "r", "e"],
    // MT-101 — silence the table-nav hook while the drawer is open so
    // it doesn't double-fire mark.mutate alongside the drawer's own
    // letter shortcuts. The legacy job-drawer on this surface uses its
    // own onSkip/onApply so the gate is symmetric with /triage.
    disabled: selected != null,
    onShortcut: (key, job, _index, { shift }) => {
      if (key === "e") {
        if (shift && selectedIds.length > 0) {
          bulkArchiveM.mutate(selectedIds);
        } else {
          archiveM.mutate(job.id);
        }
        return;
      }
      const action = SHORTCUT_TO_ACTION[key];
      if (!action) return;
      if (shift && selectedIds.length > 0) {
        bulkMarkAction(selectedIds, action)
          .then((r) => {
            toast.success(`Marked ${r.accepted} ${action}`);
            qc.invalidateQueries({ queryKey: ["jobs"] });
          })
          .catch((err: unknown) =>
            toast.error(err instanceof Error ? err.message : "Failed"),
          );
      } else {
        // MT-109 — emit before the optimistic mutate so the funnel
        // timestamp tracks the click.
        trackRowAction(job, action, "row");
        mark.mutate({ id: job.id, action });
      }
    },
  });

  // ``b`` (drawer-open) → block company. Sits alongside the
  // a/s/n/i/o/r/e mapping handled by useTableKeyboardNav above; we
  // gate it on ``selected != null`` so the shortcut never fires when
  // the operator is just scrubbing the table with j/k. ⌘B / Ctrl+B
  // continues to toggle the sidebar from useGlobalKeyboardShortcuts —
  // we explicitly skip those modifier combinations here.
  const activeJobId = selected?.id ?? null;
  useEffect(() => {
    if (activeJobId == null) return;
    const handler = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
      if (e.key !== "b" && e.key !== "B") return;
      const tgt = e.target as HTMLElement | null;
      if (tgt) {
        const tag = tgt.tagName;
        if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
        if (tgt.isContentEditable) return;
      }
      e.preventDefault();
      blacklistM.mutate(activeJobId);
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [activeJobId, blacklistM]);

  // Keep the funnel totals consistent with the table. When the page is
  // locked to a terminal user_action, the table includes archived rows;
  // so must the HiringFunnel stats, or the "Applied: 7" card will show
  // a different count than the rows on screen.
  const statsFilters = useMemo(() => {
    const base = jobsFiltersToStatsParams(filters);
    if (lockAction && lockAction !== "archived") {
      return { ...base, include_archived: true };
    }
    return base;
  }, [filters, lockAction]);

  // Persist the Stats disclosure state across reloads. localStorage is keyed
  // per-route so /jobs and the Applied/Skipped pages don't share a flag.
  const [statsOpen, setStatsOpen] = useState<boolean>(false);
  useEffect(() => {
    if (typeof window === "undefined") return;
    const raw = window.localStorage.getItem(STATS_OPEN_STORAGE_KEY);
    if (raw === "1") setStatsOpen(true);
  }, []);
  const handleStatsToggle = useCallback(
    (e: SyntheticEvent<HTMLDetailsElement>) => {
      const open = e.currentTarget.open;
      setStatsOpen(open);
      if (typeof window !== "undefined") {
        window.localStorage.setItem(STATS_OPEN_STORAGE_KEY, open ? "1" : "0");
      }
    },
    [],
  );

  // Manual refresh: invalidate every ["jobs", ...] query (list + facets +
  // stats all share that prefix in TanStack Query's structural match), so
  // the table, funnel, and filter counts refetch in one click. Hook into
  // `useIsFetching` on the same prefix to spin the icon while anything is
  // in flight.
  const jobsFetching = useIsFetching({ queryKey: ["jobs"] });
  const handleRefresh = useCallback(() => {
    qc.invalidateQueries({ queryKey: ["jobs"] });
  }, [qc]);

  return (
    <div className="grid gap-4">
      {/* Funnel collapsed by default on /jobs so the table lives above the
          1080p fold. Users who want the chart + sparkline click the
          disclosure triangle; the Applied / Skipped / Archived routes keep
          their own expanded funnel since those pages ARE the stat view.
          `open` state persists to localStorage so it survives reloads. */}
      <details
        className="group rounded-md border bg-muted/30"
        open={statsOpen}
        onToggle={handleStatsToggle}
      >
        <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2 text-xs font-medium text-muted-foreground transition-colors hover:bg-accent/40 [&::-webkit-details-marker]:hidden">
          <span className="inline-block size-2 rotate-0 border-y-[4px] border-l-[6px] border-y-transparent border-l-current transition-transform group-open:rotate-90" aria-hidden="true" />
          Stats
        </summary>
        <div className="px-3 pb-3 pt-1">
          <HiringFunnel filters={statsFilters} />
        </div>
      </details>
      <div className="flex items-center justify-between">
        <h1 className="text-lg font-semibold">{title}</h1>
        <div className="flex items-center gap-2">
          <button
            type="button"
            aria-label="Refresh jobs and stats"
            title="Refresh jobs and stats"
            className="inline-flex items-center gap-1 rounded border px-2 py-1.5 text-sm text-foreground hover:bg-accent disabled:opacity-40"
            disabled={jobsFetching > 0}
            onClick={handleRefresh}
          >
            <RefreshCw
              className={`size-4${jobsFetching > 0 ? " animate-spin" : ""}`}
              aria-hidden="true"
            />
          </button>
          {/* Bulk actions now live in the sticky BulkActionBar below —
              the header only keeps the refresh affordance. */}
        </div>
      </div>

      {/* Toolbar is rendered OUTSIDE the conditional table block so it
          stays mounted even when the table swaps to the empty-state
          card. Previously the search input unmounted the moment the
          user typed a character that narrowed results to zero — and the
          focus (and any in-flight keystroke) vanished with it. */}
      <JobsToolbar
        filters={filters}
        actionCounts={actionCounts}
        workTypeCounts={workTypeCounts}
        countryCounts={facets?.country ?? []}
        sourceCounts={facets?.source ?? []}
        searchInputRef={searchInputRef}
        lockAction={Boolean(lockAction)}
        noMatches={showEmpty && filters.activeCount > 0}
      />

      {isError && (
        <div className="rounded border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
          {error instanceof Error ? error.message : "Failed to load jobs"}
        </div>
      )}

      {showEmpty ? (
        <EmptyState
          icon={Inbox}
          title={
            filters.activeCount > 0
              ? "No jobs match your filters"
              : ingestRunning || scoreRunning
                ? "Pipeline is working — hang tight"
                : "No scored jobs yet"
          }
          description={
            filters.activeCount > 0
              ? "Try widening the filters, switching the Action tab (e.g. All / Applied / Skipped), or clearing everything."
              : ingestRunning && !scoreRunning
                ? "Ingest is running; new jobs will appear once scoring catches up."
                : scoreRunning
                  ? "Scoring is running; rows will appear as results land."
                  : "Start the ingest + score processes from the Ingest and Score pages to populate this list."
          }
          action={
            filters.activeCount > 0
              ? {
                  label: `Clear filters (${filters.activeCount})`,
                  onClick: () => filters.reset(),
                }
              : undefined
          }
        />
      ) : (
        <>
          {/* Escalation affordance: when the current page is fully selected
              but more rows match on other pages, offer a "Select all N"
              flip. Drops the ids payload in favour of a server-side
              matchAll payload once the backend supports it. */}
          {selectedIds.length === filters.pageSize &&
            (data?.total ?? 0) > filters.pageSize && (
              <SelectAllBanner
                pageSize={filters.pageSize}
                total={data?.total ?? 0}
                selectAllMatching={selectAllMatching}
                onSelectAllMatching={() => setSelectAllMatching(true)}
                onClear={clearSelection}
              />
            )}
          {/* Mobile: stacked card list. Desktop: the full 15-column
              table. Both render the same ``items`` so bulk + drawer
              wire-up works on either surface. */}
          <div className="sm:hidden">
            <JobCardList
              jobs={items}
              onOpen={openJob}
              selectedIds={selectedIds}
              onToggleSelect={(id) =>
                setSelectedIds((prev) =>
                  prev.includes(id)
                    ? prev.filter((p) => p !== id)
                    : [...prev, id],
                )
              }
              actions={(row) => [
                {
                  label: "Mark Applied",
                  onClick: () => {
                    trackRowAction(row, "applied", "card");
                    mark.mutate({ id: row.id, action: "applied" });
                  },
                },
                {
                  label: "Mark Skipped",
                  onClick: () => {
                    trackRowAction(row, "skipped", "card");
                    mark.mutate({ id: row.id, action: "skipped" });
                  },
                },
                {
                  label: "Queue",
                  onClick: () => mark.mutate({ id: row.id, action: "next" }),
                },
                {
                  label: "Interview",
                  onClick: () => mark.mutate({ id: row.id, action: "interview" }),
                },
                {
                  label: "Offer",
                  onClick: () => mark.mutate({ id: row.id, action: "offer" }),
                },
                {
                  label: "Rejected",
                  onClick: () => mark.mutate({ id: row.id, action: "rejected" }),
                },
                {
                  label: "Archive",
                  onClick: () => archiveM.mutate(row.id),
                  destructive: true,
                },
                {
                  label: "Blacklist company",
                  onClick: () => blacklistM.mutate(row.id),
                  destructive: true,
                },
                {
                  label: "Open JD",
                  onClick: () => {
                    if (row.url) window.open(row.url, "_blank");
                  },
                },
              ]}
            />
          </div>
          <div className="hidden sm:block">
            <DataTable
              data={items}
              columns={columns}
              isLoading={isLoading}
              densityPref={{ scope: "jobs", defaultDensity: "compact" }}
              // Dedup column ships hidden — it's quiet telemetry, not a
              // first-paint concern. Users flip it on from the Columns menu;
              // their preference then wins on every subsequent render.
              defaultColumnVisibility={{
                source: false,
                duplicate_of: false,
                posting_date: false,
                collection_date: false,
              }}
              sorting={sortingState}
              onSortingChange={handleSortingChange}
              activeRowIndex={activeIndex}
              onRowClick={(row) => openJob(row)}
              onRowsSelected={(rows) => setSelectedIds(rows.map((r) => r.id))}
              onVisibleRowsChange={setTableRows}
              rowClassName={(row) =>
                // Acted-on rows get a subtle left-rule + muted text instead of
                // a blanket opacity-50 (which was washing out the desaturated
                // score badge too). Strike-through lives on the role_title cell
                // only — see `isRowActedOn` above.
                isRowActedOn(row)
                  ? "border-l-2 border-muted-foreground/40 text-muted-foreground"
                  : ""
              }
              contextMenuActions={(row) => [
                {
                  label: "Mark Applied",
                  onClick: () => {
                    trackRowAction(row, "applied", "context_menu");
                    mark.mutate({ id: row.id, action: "applied" });
                  },
                },
                {
                  label: "Mark Skipped",
                  onClick: () => {
                    trackRowAction(row, "skipped", "context_menu");
                    mark.mutate({ id: row.id, action: "skipped" });
                  },
                },
                {
                  // "Queue" uses the active-verb form in the menu, while the
                  // resulting badge / pill reads "Queued" — verb vs state is
                  // the v2 vocabulary split.
                  label: "Queue",
                  onClick: () => mark.mutate({ id: row.id, action: "next" }),
                },
                {
                  label: "Interview",
                  onClick: () => mark.mutate({ id: row.id, action: "interview" }),
                },
                {
                  label: "Offer",
                  onClick: () => mark.mutate({ id: row.id, action: "offer" }),
                },
                {
                  label: "Rejected",
                  onClick: () => mark.mutate({ id: row.id, action: "rejected" }),
                },
                {
                  label: "Archive",
                  onClick: () => archiveM.mutate(row.id),
                },
                {
                  label: "Blacklist company",
                  onClick: () => blacklistM.mutate(row.id),
                },
                {
                  label: "Open JD",
                  onClick: () => {
                    if (row.url) window.open(row.url, "_blank");
                  },
                },
              ]}
            />
          </div>
        </>
      )}

      {!showEmpty && <JobsSummaryRow rows={items} />}

      {!showEmpty && (
        <PaginationControls filters={filters} total={data?.total ?? 0} loading={isLoading} />
      )}

      <JobDrawer
        job={selected}
        onClose={closeJob}
        onOpenDup={openDup}
        // Prefer the TanStack Table row model (filtered + sorted as
        // rendered) so the drawer's auto-advance and ←/→ navigation
        // skip rows the user filtered out instead of bouncing through
        // the raw API queue. ``items`` is the fallback for the very
        // first paint before <DataTable> has emitted.
        visibleJobs={tableRows.length > 0 ? tableRows : items}
        onNavigate={openJob}
      />
      {/* MT-106 / MT-309 — sparkle on Mark Offer. The hook re-keys the
          burst on each fire so successive offers re-animate. */}
      {offerBurst > 0 && <OfferBurst key={offerBurst} />}
      <BulkActionBar
        selectedIds={selectedIds}
        onApply={applyBulkAction}
        onArchive={() => bulkArchiveM.mutate(selectedIds)}
        onRescore={() => rescoreM.mutate(selectedIds)}
        onClear={clearSelection}
        disabled={bulkArchiveM.isPending || rescoreM.isPending}
      />
    </div>
  );
}
