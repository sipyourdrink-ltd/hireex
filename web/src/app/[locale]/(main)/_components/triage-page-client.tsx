"use client";

/**
 * TriagePageClient — DashboardShell composition for the ``/triage`` route.
 *
 * Replaces the legacy ``JobsPageClient`` body on the triage entry point
 * (per HANDOFF.md §4) with the Oat Milk shell:
 *   • DashboardShell hosts the editorial top bar, "Good morning" greeting,
 *     five-KPI StatsStrip, filter row, TanStack Table and sticky bulk bar.
 *   • Score column renders ``<TierRing score={row.match_score} size={48} />``
 *     in place of the flat numeric badge so each row carries the
 *     conic-gradient tier ring.
 *   • ScoreDrawer mounts at page scope, opens on row activation, and
 *     auto-advances via j/k.
 *
 * Every existing TanStack Query hook (rows / stats / facets / procs) and
 * every existing mutation (mark / archive / blacklist / bulk / rescore)
 * remains untouched — the rendering shell is the only thing that moved.
 *
 * Other locked-action routes (``/applied``, ``/skipped``, …) keep using
 * ``JobsPageClient`` so its lock-action behaviour stays intact.
 */

import {
  keepPreviousData,
  useIsFetching,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import type { ColumnDef, SortingState } from "@tanstack/react-table";
import { Inbox, RefreshCw } from "lucide-react";
import { useTheme } from "next-themes";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import { buildStats } from "@/app/[locale]/(main)/_components/build-stats";
import { RowActions } from "@/app/[locale]/(main)/_components/row-actions";
import { EmptyState } from "@/components/empty-state";
import {
  DashboardShell,
} from "@/components/hireex/dashboard-shell";
import { HomepageStatsRow } from "@/components/hireex/homepage-stats-row";
import { NarrativeHeadline } from "@/components/hireex/narrative-headline";
import {
  ScoreDrawer,
  type DrawerAction,
  type ScoreDrawerRow,
} from "@/components/hireex/score-drawer";
import { TierRing } from "@/components/hireex/tier-ring";
import { TierRingHoverSummary } from "@/components/hireex/tier-ring-hover-summary";
import { CapHitStrip } from "@/components/upsell/CapHitStrip";
import { ScrollEndAnchor } from "@/components/upsell/ScrollEndAnchor";
import { ActiveFilterChips } from "@/components/jobs/active-filter-chips";
import { BulkActionBar } from "@/components/jobs/bulk-action-bar";
import { DupBadge } from "@/components/jobs/dup-badge";
import { JobStreamList } from "@/components/jobs/job-stream-card";
import { JobSwipeDeck } from "@/components/jobs/job-swipe-deck";
import { JobsToolbar as NerdPackJobsToolbar } from "@/components/jobs/jobs-toolbar";
import { PaginationControls } from "@/components/jobs/pagination-controls";
import { UserActionBadge } from "@/components/jobs/user-action-badge";
import { DataTable } from "@/components/ui/data-table";
// MT-801 — lazy-user surfaces:
//   • JobsToolbar (the new four-chip filter row with density toggle).
//   • TriageRowList (compact virtualised row layout for the dense view).
//   • PipelineStatusPill (slot owned by MT-803; stub renders nothing).
import { JobsToolbar as TriageToolbar } from "@/app/[locale]/(main)/_components/jobs-toolbar";
import { TriageRowList } from "@/components/triage/triage-row-list";
import { PipelineStatusPill } from "@/components/triage/pipeline-status-pill";
import {
  useCommandPalette,
  type BulkMarkTarget,
} from "@/hooks/use-command-palette";
import { FOCUS_SEARCH_EVENT } from "@/hooks/use-global-nav-shortcuts";
import {
  jobsFiltersToApiParams,
  jobsFiltersToStatsParams,
  useJobsFilters,
} from "@/hooks/use-jobs-filters";
import { useTableKeyboardNav } from "@/hooks/use-table-keyboard-nav";
import { useCelebration } from "@/hooks/use-celebration";
import {
  postedWithinToIso,
  useTriageFilters,
  type TriageWorkType,
} from "@/hooks/use-triage-filters";
import { track } from "@/lib/analytics";
import { useEntitlement } from "@/lib/entitlements";
import { type Plan, usePlan } from "@/lib/plan";
import {
  archiveJob,
  blacklistCompany,
  bulkArchive,
  bulkMarkAction,
  getJob,
  getJobFacets,
  getJobStats,
  getProcs,
  getStatsAggregate,
  listJobs,
  markAction,
  procAction,
  rescore,
  unarchiveJob,
  type Job,
  type JobAction,
  type JobListResponse,
  type ProcAction,
  type ProcName,
  type ProcStatus,
} from "@/lib/api";
import type { ActionPill, WorkType } from "@/hooks/use-jobs-filters";

// Shared Intl.RelativeTimeFormat — reused across Posted / Collected cells
// so each render doesn't reinstantiate the formatter.
const RTF = new Intl.RelativeTimeFormat(undefined, {
  style: "short",
  numeric: "auto",
});

/** Short "3d ago" / "2h ago" / "—" timestamp formatter. */
function formatRelativeShort(iso: string | null | undefined): string {
  if (!iso) return "—";
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return "—";
  const seconds = (t - Date.now()) / 1000;
  const abs = Math.abs(seconds);
  if (abs < 60) return RTF.format(Math.round(seconds), "second");
  if (abs < 3600) return RTF.format(Math.round(seconds / 60), "minute");
  if (abs < 86400) return RTF.format(Math.round(seconds / 3600), "hour");
  if (abs < 86400 * 30)
    return RTF.format(Math.round(seconds / 86400), "day");
  if (abs < 86400 * 365)
    return RTF.format(Math.round(seconds / (86400 * 30)), "month");
  return RTF.format(Math.round(seconds / (86400 * 365)), "year");
}

function isRowActedOn(job: Job): boolean {
  return Boolean(job.user_action) && job.user_action !== "next";
}

interface RowActionHandlers {
  onApply: (job: Job) => void;
  onSkip: (job: Job) => void;
  onSave: (job: Job) => void;
}

function buildColumns(
  onOpenDup: (id: number) => void,
  rowActions: RowActionHandlers,
): ColumnDef<Job>[] {
  return [
    {
      accessorKey: "match_score",
      header: "Score",
      // TierRing replaces the flat numeric badge per HANDOFF §4. The ring
      // pulls its colour from --tier-applied/next/maybe/skip, so dark
      // mode and any future preset just work. TierRingHoverSummary
      // (T-501) wraps the ring with a compact "why it fits" card so
      // operators can scan without opening the drawer; the wrapper is
      // a sibling, TierRing props stay untouched.
      cell: ({ row }) => (
        <TierRingHoverSummary row={row.original}>
          <TierRing score={row.original.match_score ?? 0} size={48} />
        </TierRingHoverSummary>
      ),
    },
    {
      accessorKey: "role_title",
      header: "Title",
      cell: ({ row }) => (
        <span
          className={
            isRowActedOn(row.original) ? "line-through" : undefined
          }
        >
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
        <UserActionBadge action={row.original.user_action} />
      ),
    },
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
    {
      accessorKey: "duplicate_of",
      header: "Dup",
      enableSorting: false,
      cell: ({ row }) =>
        row.original.duplicate_of ? (
          <DupBadge job={row.original} onOpen={onOpenDup} />
        ) : null,
    },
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
    {
      // MT-10 row affordance — Apply / Skip / Save in icon-on-hover
      // form. The id is synthetic (not an accessorKey) because the
      // column is purely presentational. Click events stop propagating
      // so the row's openJob() handler doesn't fire underneath the
      // button.
      id: "row_actions",
      header: "",
      enableSorting: false,
      cell: ({ row }) => (
        <div onClick={(event) => event.stopPropagation()}>
          <RowActions
            onApply={() => rowActions.onApply(row.original)}
            onSkip={() => rowActions.onSkip(row.original)}
            onSave={() => rowActions.onSave(row.original)}
          />
        </div>
      ),
    },
  ];
}

/** Project a Job onto the ScoreDrawer's display shape. The drawer wants
 *  presentation strings (already-formatted relative dates, sanitised
 *  reasoning HTML) rather than raw API fields. Reasoning passes through
 *  as plain text — the backend has no per-row HTML mark-up yet. */
function jobToDrawerRow(job: Job): ScoreDrawerRow {
  // Status normalisation: ScoreDrawer's union differs slightly from
  // JobAction (drawer adds "queued", "blocked", "archived"; JobAction
  // uses "next" for the queued state). Map deliberately.
  const status: ScoreDrawerRow["status"] = (() => {
    switch (job.user_action) {
      case "applied":
        return "applied";
      case "skipped":
        return "skipped";
      case "next":
        return "queued";
      case "interview":
        return "interview";
      case "offer":
        return "offer";
      case "rejected":
        return "rejected";
      default:
        return "new";
    }
  })();
  // MT-126: reasoning is plain text. The drawer renders it through
  // React's default text-node escaping; the server-side sanitiser in
  // ``core.scoring.sanitisation.strip_html`` keeps the column free of
  // HTML at write- and cross-tenant-copy time.
  const reasoning = (job.reasoning ?? "").trim();

  return {
    id: String(job.id),
    company: job.company_title,
    title: job.role_title,
    location: job.role_location ?? "—",
    postedRelative: formatRelativeShort(job.posting_date),
    url: job.url ?? "",
    score: Math.round(job.match_score ?? 0),
    axes: {
      role_fit: job.role_fit ?? 0,
      stack_match: job.stack_match ?? 0,
      ai_depth: job.ai_depth ?? 0,
      salary_potential: job.salary_potential ?? 0,
      growth: job.growth ?? 0,
    },
    reasoning,
    // MT-311: forward the one-sentence summary the scorer ships next to
    // ``reasoning``. The drawer falls back to ``firstSentence(reasoning)``
    // for legacy rows where the field is null.
    reasoningSummary: job.reasoning_summary ?? null,
    tailoringHint: job.tailoring_hint ?? "No tailoring hint yet.",
    // MT-318: structured CV ↔ JD match evidence; null on legacy rows so
    // the drawer hides the "What we matched" block.
    matchEvidence: job.match_evidence ?? null,
    // MT-317: dealbreaker reason drives the polite empty-state on
    // rejected rows.
    dealbreakerReason: job.dealbreaker_reason ?? null,
    status,
  };
}

/** Map the ScoreDrawer's action vocabulary onto the API's JobAction set,
 *  routing the specials (archive / block / skip alias) to the right
 *  mutation at the call-site. Returning ``null`` here means the action
 *  needs special handling. */
function drawerActionToJobAction(action: DrawerAction): JobAction | null {
  switch (action) {
    case "applied":
      return "applied";
    case "skip":
      return "skipped";
    case "queue":
      return "next";
    case "interview":
      return "interview";
    case "offer":
      return "offer";
    case "rejected":
      return "rejected";
    case "archive":
    case "block":
      return null;
  }
}

/** MT-801 — localStorage key for the operator-chosen triage row density.
 *  Default = "comfortable" (existing card deck per MT-290 lazy-user UX).
 *  "compact" = the denser tabular layout reachable via the toolbar
 *  toggle. The toggle is hidden below md so mobile always renders the
 *  card deck. */
const TRIAGE_DENSITY_KEY = "hireex.triage.density";

/** MT-926 — localStorage key that throttles the post-apply upsell toast
 *  to once per 24 h. Value = ISO timestamp of last shown time. */
const POST_APPLY_TOAST_KEY = "hireex.post_apply.shown_at";
const POST_APPLY_TOAST_TTL_MS = 24 * 60 * 60 * 1000;

/** Returns true if the 24 h throttle window has not expired yet. */
function postApplyToastThrottled(): boolean {
  if (typeof window === "undefined") return false;
  try {
    const raw = window.localStorage.getItem(POST_APPLY_TOAST_KEY);
    if (!raw) return false;
    const ts = Number(raw);
    return Number.isFinite(ts) && Date.now() - ts < POST_APPLY_TOAST_TTL_MS;
  } catch {
    return false;
  }
}

/** Records the current timestamp as the last-shown instant. */
function markPostApplyToastShown(): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(POST_APPLY_TOAST_KEY, String(Date.now()));
  } catch {
    /* ignore quota errors */
  }
}

function readTriageDensity(): "compact" | "comfortable" {
  if (typeof window === "undefined") return "comfortable";
  try {
    const raw = window.localStorage.getItem(TRIAGE_DENSITY_KEY);
    return raw === "compact" ? "compact" : "comfortable";
  } catch {
    return "comfortable";
  }
}

/** Greet using the HANDOFF default; userName falls back to "there" when
 *  the backend has nothing on file (multi-tenant SaaS — the seed used
 *  to be "Alex" from the single-user local app, retired post-MT-19). */
const DEFAULT_USER_NAME = "there";

/** Per-plan canonical daily ranked-jobs cap. Mirrors
 *  ``core/billing/plans.py::PLANS[*].ranked_jobs_per_day`` so the
 *  triage strip can compute the spent ratio without an extra round
 *  trip. ``null`` = unlimited (Pro). */
const RANKED_JOBS_PER_DAY: Readonly<Record<Plan, number | null>> = {
  free: 20,
  plus: 30,
  pro: null,
} as const;
const RANKED_JOBS_METRIC = "ranked_jobs_per_day";
/** Surface the cap-hit strip once 80% of the daily ranked-jobs window
 *  has been consumed. Mounting earlier lets the anchor dwell next to
 *  the user's flow instead of popping in at the very last row. */
const CAP_HIT_SHOW_RATIO = 0.2;

/** Aggregate the per-process states into the DashboardShell's tri-state
 *  run flag. "running" wins the moment any pipeline process is up. */
function deriveRunState(procs: ProcStatus[] | undefined): "idle" | "running" | "paused" {
  if (!procs || procs.length === 0) return "idle";
  if (procs.some((p) => p.state === "running")) return "running";
  if (procs.some((p) => p.state === "paused")) return "paused";
  return "idle";
}

export function TriagePageClient() {
  const qc = useQueryClient();
  const router = useRouter();
  const tAnchors = useTranslations("app.anchors");
  const { resolvedTheme, setTheme } = useTheme();
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);

  // MT-330: row-controls strip (filters, axes, weights) was previously
  // gated on the localStorage Advanced toggle that any signed-in user
  // could flip. The toggle is gone; gate is now ``nerd_pack`` (admins
  // and paid Nerd Pack subscribers see the engineering chrome; Free /
  // Plus / Pro stay on the clean triage view).
  const advancedOn = useEntitlement("nerd_pack");
  const { plan, capRemaining, ready: planReady } = usePlan();
  // Spent ratio = (cap_total - remaining) / cap_total. Surfaces the
  // strip when ``remaining / cap_total <= 0.20`` (i.e. ≥ 80% spent),
  // matching the WIP STATUS threshold. Pro = unlimited so the ratio
  // never trips; Free / Plus use the canonical mapping above.
  const capTotal = RANKED_JOBS_PER_DAY[plan];
  const remaining = capRemaining(RANKED_JOBS_METRIC);
  const showCapHit =
    planReady &&
    capTotal != null &&
    Number.isFinite(remaining) &&
    remaining / capTotal <= CAP_HIT_SHOW_RATIO;
  // Suggested upgrade target: free → plus, plus → pro. The strip is
  // dead weight on Pro (unlimited) so the conditional above already
  // short-circuits.
  const capSuggestedPlan: Plan = plan === "free" ? "plus" : "pro";

  const [selected, setSelected] = useState<Job | null>(null);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [selectAllMatching, setSelectAllMatching] = useState(false);
  // MT-106 / MT-309 — celebration peak-moment cosmetics: badge pulse on
  // apply / offer + sparkle burst on offer + soft haptic on commit.
  const {
    justChangedId,
    offerBurst,
    fire: celebrate,
    OfferBurst,
  } = useCelebration();
  // Mirror of ``table.getRowModel().rows.map(r => r.original)`` updated by
  // <DataTable onVisibleRowsChange>. The drawer's auto-advance and ←/→
  // navigation iterate this list so j/k respect the filtered + sorted set
  // the user actually sees, not the raw API queue.
  const [tableRows, setTableRows] = useState<Job[]>([]);
  const setPaletteOpen = useCommandPalette((s) => s.setOpen);
  const setPaletteSelection = useCommandPalette((s) => s.setSelection);
  const clearPaletteSelection = useCommandPalette((s) => s.clearSelection);
  const setJobsContext = useCommandPalette((s) => s.setJobsContext);
  const filters = useJobsFilters();
  const triageFilters = useTriageFilters();
  // Default = comfortable (existing card deck) per MT-801 + MT-290.
  // We hydrate from localStorage after mount so SSR markup matches the
  // client default; no hydration mismatch.
  const [density, setDensityState] = useState<"compact" | "comfortable">(
    "comfortable",
  );
  useEffect(() => {
    setDensityState(readTriageDensity());
  }, []);
  const setDensity = useCallback((next: "compact" | "comfortable") => {
    setDensityState(next);
    if (typeof window === "undefined") return;
    try {
      window.localStorage.setItem(TRIAGE_DENSITY_KEY, next);
    } catch {
      /* ignore quota / storage-unavailable errors */
    }
  }, []);
  const searchInputRef = useRef<HTMLInputElement | null>(null);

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

  const sortingState: SortingState = useMemo(() => {
    if (!filters.sort) return [];
    const desc = filters.sort.startsWith("-");
    const id = desc ? filters.sort.slice(1) : filters.sort;
    return [{ id, desc }];
  }, [filters.sort]);
  const handleSortingChange = (
    updater: SortingState | ((prev: SortingState) => SortingState),
  ) => {
    const next =
      typeof updater === "function" ? updater(sortingState) : updater;
    if (next.length === 0) {
      filters.setSort("-final_score");
      return;
    }
    const first = next[0];
    filters.setSort(first.desc ? `-${first.id}` : first.id);
  };

  // MT-801 — merge the lazy-user triage filter values (source / work_type /
  // posted_within / score_floor) on top of the heavier `useJobsFilters`
  // params. Triage filters set values only when explicitly chosen; they
  // override the heavier hook's matching keys when both are present so a
  // visible chip in the toolbar always wins.
  //
  // MT-978: ``posted_within`` is kept as the BUCKET TOKEN here, not the
  // ISO timestamp it expands to. The ISO is computed inside ``queryFn``
  // at fetch time. Reason: ``postedWithinToIso`` calls ``new Date()``
  // for the buckets that aren't "any", so baking the ISO into ``apiParams``
  // would make the React Query queryKey content drift on every render
  // (Date.now() advances ms-by-ms) → observer re-subscribes → setState
  // → re-render → React error #185. The bucket token is stable across
  // renders for the same chip selection, so the query key is stable too.
  const apiParams = useMemo(() => {
    const base = jobsFiltersToApiParams(filters);
    if (triageFilters.source.length > 0) {
      base.source_in = triageFilters.source.join(",");
    }
    if (triageFilters.work_type.length > 0) {
      // The backend enum is upper-cased; the lazy-user URL keeps the
      // human-readable lowercase tokens (remote / hybrid / onsite /
      // unknown) so deep-links stay copy-pasteable.
      base.work_type_in = triageFilters.work_type
        .map((wt: TriageWorkType) => wt.toUpperCase())
        .join(",");
    }
    if (triageFilters.score_floor != null) {
      base.min_score = triageFilters.score_floor;
    }
    return {
      ...base,
      // Stable bucket token for the queryKey; ISO is materialised in queryFn.
      posted_within: triageFilters.posted_within,
    };
    // Spread state primitives into the dep list so the memo doesn't
    // recompute on every render (filters / triageFilters are fresh
    // object references each render — that alone wouldn't change the
    // query-key hash, but stabilising the memo also keeps downstream
    // ``useEffect``s with apiParams in their dep arrays from firing).
    // eslint-disable-next-line react-hooks/exhaustive-deps -- depending on the spread fields below
  }, [
    filters.action,
    filters.min_score,
    filters.max_score,
    filters.remote_only,
    filters.work_type_in.join(","),
    filters.posted_after,
    filters.collected_after,
    filters.company_in.join(","),
    filters.country_in.join(","),
    filters.source_in.join(","),
    filters.is_archived,
    filters.q,
    filters.sort,
    filters.page,
    filters.pageSize,
    triageFilters.source.join(","),
    triageFilters.work_type.join(","),
    triageFilters.posted_within,
    triageFilters.score_floor,
  ]);

  const { data, isLoading, isFetching, isError, error } = useQuery({
    queryKey: ["jobs", apiParams],
    queryFn: () => {
      // Materialise ``posted_within`` → ``posted_after`` ISO at fetch
      // time so the timestamp stays accurate without polluting the
      // queryKey (see MT-978 comment above).
      const { posted_within, ...rest } = apiParams as typeof apiParams & {
        posted_within?: string;
      };
      const postedAfterIso = posted_within
        ? postedWithinToIso(posted_within as never)
        : null;
      return listJobs({
        ...rest,
        ...(postedAfterIso ? { posted_after: postedAfterIso } : {}),
      });
    },
    placeholderData: keepPreviousData,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
  });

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

  // ``columns`` is materialised below, after the ``mark`` mutation is
  // declared (the row-actions column needs to call ``mark.mutate``
  // without dragging an extra ref through useMemo). Keeping the
  // declaration a few lines down is the smallest change that wires the
  // MT-10 affordance cleanly.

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

  // Stats — debounced lightly so dragging a slider doesn't spam /jobs/stats.
  const statsParams = useMemo(
    () => jobsFiltersToStatsParams(filters),
    [filters],
  );
  const statsQuery = useQuery({
    queryKey: ["jobs", "stats", statsParams],
    queryFn: () => getJobStats(statsParams),
    staleTime: 10_000,
    refetchInterval: 30_000,
  });

  // T-504 storytelling aggregate — powers the homepage narrative block
  // (headline + 3-card secondary row) that replaces the old 5-card
  // StatsStrip on the triage route. The "week" and "headline" blocks
  // are today-anchored regardless of window, so we can hardcode
  // ``lifetime`` here and still get the right numbers for the homepage.
  const aggregateQuery = useQuery({
    queryKey: ["stats", "aggregate", "lifetime"],
    queryFn: () => getStatsAggregate("lifetime"),
    staleTime: 30_000,
    refetchInterval: 60_000,
  });

  // Procs — drives the DashboardShell run-state pill + start/stop toggle.
  const procsQuery = useQuery({
    queryKey: ["procs"],
    queryFn: getProcs,
    refetchInterval: 5_000,
  });
  const procs = procsQuery.data;
  const runState = deriveRunState(procs);

  // Mark mutation with optimistic update + Undo. Mirrors JobsPageClient
  // so the row reaction is identical between the two routes.
  type MarkArgs = { id: number; action: JobAction; silent?: boolean };
  const mark = useMutation({
    mutationFn: ({ id, action }: MarkArgs) => markAction(id, action),
    onMutate: async ({ id, action }) => {
      await qc.cancelQueries({ queryKey: ["jobs"] });
      const snapshots = qc.getQueriesData<JobListResponse>({
        queryKey: ["jobs"],
      });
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
            if (!prevActions.has(id))
              prevActions.set(id, row.user_action ?? null);
            return {
              ...row,
              user_action: action,
              user_action_ts: new Date().toISOString(),
            };
          }),
        };
        qc.setQueryData(key, next);
      }
      return { snapshots, prevActions };
    },
    onError: (err, _args, ctx) => {
      for (const [key, value] of ctx?.snapshots ?? [])
        qc.setQueryData(key, value);
      toast.error(err instanceof Error ? err.message : "Failed");
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["jobs"] });
      // MT-102 — every mark consumes the user's daily ranked-jobs window
      // server-side. Invalidate the auth cache so the cap-hit strip
      // picks up the new ``caps_remaining`` figure within the next
      // round-trip rather than dwelling on a stale snapshot until the
      // window-focus refetch fires.
      qc.invalidateQueries({ queryKey: ["auth", "me"] });
      qc.invalidateQueries({ queryKey: ["auth", "session"] });
    },
    onSuccess: (_d, args, ctx) => {
      if (args.silent) return;
      celebrate(args.id, args.action);
      const prev = ctx?.prevActions.get(args.id) ?? null;
      toast.success(`Marked ${args.action}`, {
        duration: 2500,
        action: {
          label: "Undo",
          onClick: () => {
            if (prev == null) {
              toast.info("Undo to 'none' requires backend support");
              return;
            }
            mark.mutate({ id: args.id, action: prev, silent: true });
          },
        },
      });
    },
  });

  // MT-10 row-action handlers — Apply / Skip / Save (Save = "next" in
  // the existing JobAction union). All three round-trip through the
  // optimistic `mark` mutation defined above so the row collapses with
  // an "Undo" toast without a server pause. MT-109: each handler emits
  // a structured analytics event so the apply / skip funnel can be
  // sliced by source ("row" vs "drawer" vs "bulk" vs "swipe").
  //
  // MT-926: on success for Free users, fire the post_apply_free_to_plus
  // upsell toast once per 24 h (throttled via localStorage).
  const handleRowApply = useCallback(
    (job: Job) => {
      const score = Math.round(job.match_score ?? 0);
      const tier =
        score >= 85 ? "applied" : score >= 70 ? "next" : score >= 50 ? "maybe" : "skip";
      track({
        name: "apply_click",
        props: { source: "row", jobId: job.id, score, tier },
      });
      mark.mutate({ id: job.id, action: "applied" });
      // MT-926: post-apply upsell anchor — Free users only, once per 24 h.
      if (plan === "free" && !postApplyToastThrottled()) {
        markPostApplyToastShown();
        track({ name: "post_apply_anchor_view" });
        toast.info(tAnchors("post_apply_free_to_plus"), {
          duration: 8000,
          action: {
            label: "Upgrade to Plus →",
            onClick: () => router.push("/pricing?upgrade=plus&from=post_apply"),
          },
        });
      }
    },
    [mark, plan, tAnchors, router],
  );
  const handleRowSkip = useCallback(
    (job: Job) => {
      track({
        name: "skip_click",
        props: {
          source: "row",
          jobId: job.id,
          score: Math.round(job.match_score ?? 0),
        },
      });
      mark.mutate({ id: job.id, action: "skipped" });
    },
    [mark],
  );
  const handleRowSave = useCallback(
    (job: Job) => mark.mutate({ id: job.id, action: "next" }),
    [mark],
  );
  const columns = useMemo(
    () =>
      buildColumns(openDup, {
        onApply: handleRowApply,
        onSkip: handleRowSkip,
        onSave: handleRowSave,
      }),
    [openDup, handleRowApply, handleRowSkip, handleRowSave],
  );

  // MT-616: track every pending rescore-cascade timer so an unmount
  // (or a fast nav to /account before the +20 s tick) cancels them
  // instead of letting React Query refetch ``/jobs`` against an
  // already-disposed page tree. React 19 strict-dev double-mount also
  // squared the leak — every click queued two timers per StrictMode
  // pass; the ref now holds them all and the cleanup wipes both
  // mounts cleanly.
  const rescoreTimersRef = useRef<number[]>([]);
  useEffect(() => {
    return () => {
      for (const id of rescoreTimersRef.current) window.clearTimeout(id);
      rescoreTimersRef.current = [];
    };
  }, []);

  const rescoreM = useMutation({
    mutationFn: (ids: number[]) => rescore(ids),
    onSuccess: (_, ids) => {
      track({
        name: "rescore_request",
        props: { ids, source: "bulk" },
      });
      toast.success(`Queued rescore of ${ids.length} jobs`);
      qc.invalidateQueries({ queryKey: ["jobs"] });
      // MT-105 — ``/rescore`` is async on the backend; the immediate
      // invalidate above only refreshes the queued state. Schedule
      // follow-up cascades at +6 s and +20 s so the new scores land
      // without forcing the operator to refresh manually. The
      // ``refetchInterval`` of 30 s would eventually catch this; the
      // cascade closes the gap so the user never sees the wallet
      // debited with no visible result.
      // MT-616: handles are tracked in ``rescoreTimersRef`` so the
      // unmount cleanup above cancels them — otherwise navigating to
      // /account inside the 20 s window mounted a fetch against an
      // already-disposed page tree.
      const t1 = window.setTimeout(() => {
        qc.invalidateQueries({ queryKey: ["jobs"] });
      }, 6_000);
      const t2 = window.setTimeout(() => {
        qc.invalidateQueries({ queryKey: ["jobs"] });
      }, 20_000);
      rescoreTimersRef.current.push(t1, t2);
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Failed"),
  });

  const archiveM = useMutation({
    mutationFn: (id: number) => archiveJob(id),
    onMutate: async (id) => {
      await qc.cancelQueries({ queryKey: ["jobs"] });
      const snapshots = qc.getQueriesData<JobListResponse>({
        queryKey: ["jobs"],
      });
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
      for (const [key, value] of ctx?.snapshots ?? [])
        qc.setQueryData(key, value);
      toast.error(err instanceof Error ? err.message : "Archive failed");
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["jobs"] });
      // MT-102 — archive consumes a daily action server-side; refresh
      // the cap counter so the strip can reflect it.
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
                toast.error(
                  err instanceof Error ? err.message : "Unarchive failed",
                ),
              );
          },
        },
      });
    },
  });

  // Blacklist: ``[filters].company_blacklist`` append + retroactive
  // archive on the server, plus a 10-second ``Undo`` toast that
  // unarchives every row this call flipped. The server returns just
  // the archive count, so we capture the affected ids client-side via
  // ``onMutate`` (cache scan is cheap; the alternative is changing the
  // API contract). The settings.toml entry stays put — that file is
  // the operator's "never want to see this again" intent and the
  // current API surface has no remove-from-blacklist mutation. The
  // toast description spells that out so the operator knows undoing
  // an over-eager click still leaves the company off future ingests.
  const blacklistM = useMutation({
    mutationFn: (id: number) => blacklistCompany(id),
    onMutate: async (id) => {
      const target = qc
        .getQueriesData<JobListResponse>({ queryKey: ["jobs"] })
        .flatMap(([, value]) => value?.items ?? [])
        .find((row) => row.id === id);
      const norm = (target?.company_title ?? "").trim().toLowerCase();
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
                toast.error(
                  err instanceof Error ? err.message : "Unarchive failed",
                ),
              );
          },
        },
      });
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Archive failed"),
  });

  // Pipeline toggle. ``Start`` fans out to both ``ingest`` and ``score``
  // because the operator's mental model is one pipeline; ``Stop`` does
  // the inverse. We surface a single per-action toast even when both
  // calls succeed so the bottom-right doesn't stack.
  const pipelineM = useMutation({
    mutationFn: async (
      target: { name: ProcName; action: ProcAction },
    ): Promise<void> => {
      await procAction(target.name, target.action);
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["procs"] });
    },
  });
  const toggleRun = useCallback(() => {
    const next: ProcAction = runState === "running" ? "stop" : "start";
    Promise.all([
      pipelineM.mutateAsync({ name: "ingest", action: next }),
      pipelineM.mutateAsync({ name: "score", action: next }),
    ])
      .then(() => {
        toast.success(next === "start" ? "Pipeline started" : "Pipeline stopped");
      })
      .catch((err: unknown) =>
        toast.error(
          err instanceof Error ? err.message : `${next} pipeline failed`,
        ),
      );
  }, [pipelineM, runState]);

  // Publish selection + handler into the command-palette store so ⌘K →
  // "Rescore selected" operates on the rows selected here.
  useEffect(() => {
    setPaletteSelection(selectedIds, (ids) => rescoreM.mutate(ids));
    return () => clearPaletteSelection();
  }, [selectedIds, rescoreM, setPaletteSelection, clearPaletteSelection]);

  const items = data?.items ?? [];

  // Drawer ←→ ?job= URL sync so a pasted URL hydrates the drawer.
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
  }, [filters.job, items, selected]);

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

  const clearSelection = useCallback(() => {
    setSelectedIds([]);
    setSelectAllMatching(false);
  }, []);

  const applyBulkAction = useCallback(
    (action: JobAction) => {
      if (selectedIds.length === 0) return;
      // MT-109 — bulk Apply / Skip are first-class funnel events.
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
      bulkMarkAction(selectedIds, action)
        .then((r) => {
          toast.success(`Marked ${r.accepted} ${action}`);
          qc.invalidateQueries({ queryKey: ["jobs"] });
          qc.invalidateQueries({ queryKey: ["auth", "me"] });
        })
        .catch((err: unknown) =>
          toast.error(err instanceof Error ? err.message : "Bulk mark failed"),
        );
    },
    [selectedIds, qc],
  );

  // Bridge palette actions on this route. Same set as JobsPageClient so
  // ⌘K → "Clear filters" / "Toggle remote-only" still work.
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
    // eslint-disable-next-line react-hooks/exhaustive-deps -- handlers read filters via closure each call
  }, [
    filters.remote_only,
    filters.is_archived,
    selectedIds,
    setJobsContext,
  ]);

  // Subscribe to the global `.` shortcut so vim-style focus-search works.
  useEffect(() => {
    const onFocusSearch = () => searchInputRef.current?.focus();
    window.addEventListener(FOCUS_SEARCH_EVENT, onFocusSearch);
    return () =>
      window.removeEventListener(FOCUS_SEARCH_EVENT, onFocusSearch);
  }, []);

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
    // MT-101 — suspend the table-nav listener while the drawer is open so
    // the drawer's own a/s/n/i/o/r/e/b handler is the single source of
    // truth. Without this, pressing `s` with the drawer open would fire
    // mark.mutate on whatever `activeIndex` happens to point at AND on
    // the drawer's row → two mutations + two toasts for one keystroke.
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
        mark.mutate({ id: job.id, action });
      }
    },
  });

  // ``b`` (drawer-open) → block company. The HireEx ScoreDrawer's
  // action rail already advertises this shortcut (see the score-drawer
  // ACTIONS table); the binding lives here so the page-level mutation
  // and Undo toast handle the call. Skipped while the drawer is closed
  // so the key behaves as a no-op when the operator is just scrubbing
  // the table with j/k. Modifier combinations (⌘B / Ctrl+B) are left
  // alone so useGlobalKeyboardShortcuts can keep them for the sidebar
  // toggle.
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

  // Drawer auto-advance: jump to the next/prev row in the FILTERED +
  // SORTED set the user actually sees. ``tableRows`` mirrors
  // ``table.getRowModel().rows.map(r => r.original)`` (emitted by
  // <DataTable onVisibleRowsChange>) so the cursor skips rows hidden
  // by an active filter or pushed off the page by sort. Falls back to
  // ``items`` for the very first paint before the table emits.
  const drawerCursor = tableRows.length > 0 ? tableRows : items;
  const goNext = useCallback(() => {
    if (!selected) return;
    const idx = drawerCursor.findIndex((j) => j.id === selected.id);
    if (idx < 0 || idx >= drawerCursor.length - 1) return;
    openJob(drawerCursor[idx + 1]);
  }, [drawerCursor, openJob, selected]);
  const goPrev = useCallback(() => {
    if (!selected) return;
    const idx = drawerCursor.findIndex((j) => j.id === selected.id);
    if (idx <= 0) return;
    openJob(drawerCursor[idx - 1]);
  }, [drawerCursor, openJob, selected]);

  // ScoreDrawer action handler — fans out to the right mutation per the
  // drawer's verb vocabulary and auto-advances the cursor to the next
  // row so the operator can keep triaging without reaching for j/k.
  // We snapshot ``nextRow`` BEFORE the mutation because ``archive`` and
  // ``block`` optimistically yank the current row out of the cache —
  // calling ``goNext()`` after would find ``idx = -1`` and no-op. MT-100:
  // when there is no follow-up row (the operator just acted on the tail
  // of the cursor), close the drawer rather than keeping it pinned to a
  // row that the cache mutation already removed.
  const handleDrawerAction = useCallback(
    (action: DrawerAction, rowId: string) => {
      const id = Number(rowId);
      if (!Number.isFinite(id)) return;
      const idx = drawerCursor.findIndex((j) => j.id === id);
      const nextRow =
        idx >= 0 && idx < drawerCursor.length - 1
          ? drawerCursor[idx + 1]
          : null;
      if (action === "archive") {
        archiveM.mutate(id);
        // Drop the row from any pending bulk selection so the bulk bar
        // count stays in sync with the visible table.
        setSelectedIds((s) => s.filter((x) => x !== id));
      } else if (action === "block") {
        blacklistM.mutate(id);
        setSelectedIds((s) => s.filter((x) => x !== id));
      } else {
        const jobAction = drawerActionToJobAction(action);
        if (!jobAction) return;
        mark.mutate({ id, action: jobAction });
      }
      if (nextRow) openJob(nextRow);
      else closeJob();
    },
    [archiveM, blacklistM, closeJob, drawerCursor, mark, openJob],
  );

  // Derived display fields the shell consumes.
  const queueDepth = data?.total ?? 0;
  // next-themes returns ``undefined`` during SSR / before mount; fall
  // back to the dark default the boot script writes so the server output
  // matches the first client paint.
  const theme: "light" | "dark" =
    mounted && resolvedTheme === "light" ? "light" : "dark";
  const toggleTheme = useCallback(() => {
    setTheme(theme === "dark" ? "light" : "dark");
  }, [setTheme, theme]);

  const showEmpty =
    !isLoading && !isFetching && !isError && items.length === 0;
  const jobsFetching = useIsFetching({ queryKey: ["jobs"] });
  const handleRefresh = useCallback(() => {
    qc.invalidateQueries({ queryKey: ["jobs"] });
  }, [qc]);

  // MT-10 — the row-controls strip (toolbar + filters + refresh) lives
  // behind the Advanced toggle on the default surface. Free / Plus /
  // Pro all see the same triage list with row-actions only; flipping
  // the user-menu switch reveals the JobsToolbar so power users can
  // still reach axis filters, search, and the refresh button without
  // leaving /. ``CapHitStrip`` mounts above the toolbar at ≥80% spent
  // so the upsell anchor dwells next to the list itself, not at the
  // very last row.
  // MT-801 — work-type counts re-keyed to lowercase for the lazy-user
  // toolbar (it uses "remote / hybrid / onsite / unknown" tokens; the
  // backend enum is upper-case). Pulled from the same /jobs/facets feed.
  const triageWorkTypeCounts = useMemo<
    Partial<Record<TriageWorkType, number>>
  >(() => {
    const out: Partial<Record<TriageWorkType, number>> = {};
    for (const [k, v] of Object.entries(workTypeCounts) as [
      string,
      number,
    ][]) {
      const key = k.toLowerCase() as TriageWorkType;
      out[key] = v;
    }
    return out;
  }, [workTypeCounts]);

  const filtersNode = (
    <div className="flex w-full flex-col gap-2">
      {showCapHit ? (
        <CapHitStrip
          metric={RANKED_JOBS_METRIC}
          suggestedPlan={capSuggestedPlan}
        />
      ) : null}
      {/* MT-801 — lazy-user filter toolbar + density toggle. Always
          mounted (Free / Plus / Pro all see it). Mobile keeps the
          density toggle hidden via the toolbar's own md breakpoint
          guard so the card deck stays the only mobile surface. */}
      <div className="flex w-full items-center justify-between gap-3">
        <TriageToolbar
          filters={triageFilters}
          density={density}
          onDensityChange={setDensity}
          sourceOptions={facets?.source ?? []}
          workTypeCounts={triageWorkTypeCounts}
        />
        {/* MT-803 placeholder slot (renders null until the real component
            lands). Keeps layout stable so the live pipeline pill can
            slot in without a paint shift. */}
        <PipelineStatusPill />
      </div>
      {advancedOn ? (
        <div className="flex w-full items-center justify-between gap-3">
          <NerdPackJobsToolbar
            filters={filters}
            actionCounts={actionCounts}
            workTypeCounts={workTypeCounts}
            countryCounts={facets?.country ?? []}
            sourceCounts={facets?.source ?? []}
            searchInputRef={searchInputRef}
            lockAction={false}
            // Surface the in-popover "Clear this filter / Clear all
            // filters" rescue footers when the active filter set hides
            // every row — otherwise the operator stares at the empty
            // state with no escape hatch.
            noMatches={showEmpty && filters.activeCount > 0}
          />
          <button
            type="button"
            aria-label="Refresh jobs and stats"
            title="Refresh jobs and stats"
            className="inline-flex shrink-0 items-center gap-1 rounded border border-border px-2 py-1.5 text-sm text-foreground hover:bg-accent disabled:opacity-40"
            disabled={jobsFetching > 0}
            onClick={handleRefresh}
          >
            <RefreshCw
              className={`size-4${jobsFetching > 0 ? " animate-spin" : ""}`}
              aria-hidden="true"
            />
          </button>
        </div>
      ) : filters.activeCount > 0 ? (
        // MT-303 — when Advanced is OFF and the user still has filters
        // active (set in a prior session, copied via URL, etc), surface a
        // single-line banner so they don't stare at a "broken" empty list.
        // Click "Show all" to reset; the chips below explain what's on.
        <div className="flex w-full flex-col gap-2 rounded-lg border border-border bg-muted/40 px-3 py-2 text-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-muted-foreground">
              You have {filters.activeCount} active filter
              {filters.activeCount === 1 ? "" : "s"}.
            </span>
            <button
              type="button"
              onClick={() => filters.reset()}
              className="rounded px-2 py-1 text-xs font-medium text-foreground underline-offset-2 hover:underline"
            >
              Show all
            </button>
          </div>
          <ActiveFilterChips filters={filters} />
        </div>
      ) : null}
    </div>
  );

  const tableNode = (
    <div className="flex flex-col gap-4">
      {isError && (
        <div className="rounded border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
          {error instanceof Error ? error.message : "Failed to load jobs"}
        </div>
      )}
      {showEmpty ? (
        // MT-306 — consumer-grade empty-state copy. No "ingest" / "score" /
        // "pipeline" leak; the engineering surface vocabulary stays gated
        // behind Nerd Pack. Two brand-aware branches: filtered (active
        // filter hides rows) and brewing (no rows yet for today).
        <EmptyState
          icon={Inbox}
          title={
            filters.activeCount > 0
              ? "Nothing matches the current filters."
              : "Tomorrow's shortlist is brewing."
          }
          description={
            filters.activeCount > 0
              ? "Try widening or clearing them — there's likely more in your shortlist."
              : "We refresh new roles every morning at 06:00 local time. Check back then or browse your history."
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
          {/* MT-300 / MT-301 / MT-308 — three render modes:
                - mobile (<sm): JobSwipeDeck (swipe-right=Apply, swipe-left=
                  Skip; tap = drawer); the daily-shortlist mental model.
                - desktop default (Advanced OFF): JobStreamList card stream,
                  one decision per card (Apply / Skip / Why?).
                - Advanced ON (Nerd Pack / admin): the 15-column DataTable
                  with comfortable density so titles + ring breathe.
              All three render from the same ``items`` so the drawer + bulk
              wire-up keeps working irrespective of surface. */}
          {advancedOn ? (
            <div className="hidden sm:block">
              <DataTable
                data={items}
                columns={columns}
                isLoading={isLoading}
                // MT-301 — comfortable density on the operator path so
                // the title cell breathes and the ring sits in its own
                // gutter. Scope is ``triage`` (separate from /jobs) so
                // an operator who flips to compact on /history doesn't
                // shrink the daily-shortlist surface.
                densityPref={{ scope: "triage", defaultDensity: "comfortable" }}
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
                onRowsSelected={(rows) =>
                  setSelectedIds(rows.map((r) => r.id))
                }
                onVisibleRowsChange={setTableRows}
                rowClassName={(row) =>
                  isRowActedOn(row)
                    ? "border-s-2 border-muted-foreground/40 text-muted-foreground"
                    : ""
                }
                contextMenuActions={(row) => [
                  {
                    label: "Mark Applied",
                    onClick: () => handleRowApply(row),
                  },
                  {
                    label: "Mark Skipped",
                    onClick: () => handleRowSkip(row),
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
          ) : (
            <>
              {/* Mobile (<sm): swipe deck stays the default regardless of
                  the density toggle (operator UX from MT-290). */}
              <div className="sm:hidden">
                <JobSwipeDeck
                  jobs={items}
                  onApply={handleRowApply}
                  onSkip={handleRowSkip}
                  onWhy={openJob}
                />
              </div>
              {/* Desktop (sm+): density picks the surface.
                  - comfortable: existing card stream (unchanged).
                  - compact: MT-801 dense virtualised row list. */}
              <div className="hidden sm:block">
                {density === "compact" ? (
                  <TriageRowList
                    jobs={items}
                    onApply={handleRowApply}
                    onSkip={handleRowSkip}
                    onWhy={openJob}
                    justChangedId={justChangedId}
                  />
                ) : (
                  <JobStreamList
                    jobs={items}
                    onApply={handleRowApply}
                    onSkip={handleRowSkip}
                    onWhy={openJob}
                    justChangedId={justChangedId}
                  />
                )}
              </div>
            </>
          )}
        </>
      )}
      {!showEmpty && (
        <PaginationControls
          filters={filters}
          total={data?.total ?? 0}
          loading={isLoading}
        />
      )}
      {/* Sentinel last row for the Free-only scroll-end anchor. The
          component self-fences (Plus / Pro render nothing) so it's safe
          to mount unconditionally; it intentionally lives outside the
          row map so DataTable / JobCardList don't accidentally treat
          it as a job. */}
      <ScrollEndAnchor />
    </div>
  );

  const bulkBarNode =
    selectedIds.length > 0 ? (
      <BulkActionBar
        selectedIds={selectedIds}
        onApply={applyBulkAction}
        onArchive={() => bulkArchiveM.mutate(selectedIds)}
        onRescore={() => rescoreM.mutate(selectedIds)}
        onClear={clearSelection}
        disabled={bulkArchiveM.isPending || rescoreM.isPending}
      />
    ) : undefined;

  const drawerRow = selected ? jobToDrawerRow(selected) : null;
  // Suppress the selectAllMatching value lint while it's still wired up
  // for a future server-side fan-out — referenced here to keep the state
  // fresh and so a future bulk endpoint can opt into it.
  void selectAllMatching;

  // MT-109 — emit drawer_open exactly once per logical open so the URL
  // rehydration / refresh path doesn't double-count. Keyed on the
  // selected row id so repeating the same id (back/forward) is a no-op.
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

  // MT-109 — fire cap_hit_strip_view exactly once per surface mount.
  const capHitTrackedRef = useRef(false);
  useEffect(() => {
    if (!showCapHit) {
      capHitTrackedRef.current = false;
      return;
    }
    if (capHitTrackedRef.current) return;
    capHitTrackedRef.current = true;
    track({
      name: "cap_hit_strip_view",
      props: { metric: RANKED_JOBS_METRIC, suggestedPlan: capSuggestedPlan },
    });
  }, [showCapHit, capSuggestedPlan]);

  return (
    <>
      <DashboardShell
        userName={DEFAULT_USER_NAME}
        runState={runState}
        queueDepth={queueDepth}
        stats={buildStats(statsQuery.data)}
        headline={
          <NarrativeHeadline
            headline={aggregateQuery.data?.headline}
            isLoading={aggregateQuery.isLoading}
          />
        }
        secondaryRow={
          <HomepageStatsRow
            week={aggregateQuery.data?.week}
            jobStats={statsQuery.data}
          />
        }
        filters={filtersNode}
        table={tableNode}
        bulkBar={bulkBarNode}
        onToggleRun={toggleRun}
        onOpenPalette={() => setPaletteOpen(true)}
        onToggleTheme={toggleTheme}
        theme={theme}
        // MT-309 — daily-aggregate peak strip. ``applied_today`` is the
        // single most reliable per-day signal in /jobs/stats; the strip
        // hides itself until the count crosses 1 so a fresh visit never
        // surfaces "0 decisions today".
        actionsToday={statsQuery.data?.applied_today ?? 0}
      />
      <ScoreDrawer
        open={selected != null}
        onOpenChange={(o) => {
          if (!o) closeJob();
        }}
        row={drawerRow}
        onAction={handleDrawerAction}
        onNext={goNext}
        onPrev={goPrev}
      />
      {/* MT-106 / MT-309 — peak-moment sparkle on Mark Offer. The hook
          re-keys the burst on each fire so successive offers re-animate. */}
      {offerBurst > 0 ? <OfferBurst key={offerBurst} /> : null}
    </>
  );
}
