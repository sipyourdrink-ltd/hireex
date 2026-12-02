/* MT-806 — admin Jobs Browser table.
 *
 * Operator-quoted requirement: "see ALL jobs in the database, be able
 * to sort and filter, etc., for better process control." This surface
 * is the engineering counterpart to the consumer ``/today`` shortlist
 * — every row in ``job_listings`` plus a per-row drawer that fetches
 * ``/admin/jobs/{id}/scores`` to show who scored it and at what.
 *
 * Style: tight Apple-style rows that mirror :file:`../../users/_components/
 * users-table.tsx`. No shadcn dialog stack; the drawer is a slide-in
 * panel on desktop, full-height sheet on mobile.
 *
 * The filter set is the minimum needed for "process control" on a
 * single-tenant ingest: source, work_type, posted_within (24h/7d/30d),
 * min/max aggregate score, and a free-text role/company ILIKE. The
 * sort menu offers four canonical orderings keyed by a literal-fragment
 * lookup on the backend.
 */
"use client";

import { useTranslations } from "next-intl";
import { useEffect, useState } from "react";

import {
  type AdminJobRow,
  type AdminJobScoreRow,
  type AdminJobsBrowseFilters,
  useAdminJobScores,
  useAdminJobsBrowse,
} from "@/lib/admin";

const PAGE_SIZE = 50;

/** Available sort keys must match the backend's ``_SORT_FRAGMENTS``. */
const SORT_OPTIONS = [
  "posting_date_desc",
  "posting_date_asc",
  "max_score_desc",
  "avg_score_desc",
] as const;

const POSTED_WITHIN_OPTIONS = ["24h", "7d", "30d"] as const;

const WORK_TYPE_OPTIONS = ["remote", "hybrid", "onsite", "unknown"] as const;

function fmtDate(iso: string | null): string {
  if (!iso) return "—";
  return iso.slice(0, 10);
}

function fmtScore(value: number | null): string {
  if (value == null) return "—";
  return value.toFixed(0);
}

export function JobsBrowserTable(): React.ReactElement {
  const t = useTranslations("admin.jobs_browser");
  const [filters, setFilters] = useState<AdminJobsBrowseFilters>({
    sort: "posting_date_desc",
    limit: PAGE_SIZE,
    offset: 0,
  });
  // The drawer's current target — non-null while open. Switching jobs
  // is a synchronous setState; the drawer suspends on the new query.
  const [drawerJobId, setDrawerJobId] = useState<number | null>(null);

  // Filter changes reset the offset so the operator never lands on a
  // phantom "page 3 of 1". Mirrors the /admin/users behaviour.
  useEffect(() => {
    setFilters((f) => (f.offset === 0 ? f : { ...f, offset: 0 }));
  }, [filters.q, filters.source, filters.workType, filters.postedWithin,
      filters.minScore, filters.maxScore, filters.sort]);

  const { data, isLoading, isError, error, refetch, isFetching } =
    useAdminJobsBrowse(filters);

  const pageNumber = Math.floor((filters.offset ?? 0) / PAGE_SIZE) + 1;
  const hasMore = data?.has_more ?? false;
  const canPrev = (filters.offset ?? 0) > 0;
  const canNext = hasMore;

  return (
    <section className="space-y-4">
      <header className="flex items-baseline justify-between">
        <div>
          <h2 className="text-lg font-medium">{t("title")}</h2>
          <p className="text-xs text-muted-foreground">{t("subtitle")}</p>
        </div>
      </header>
      <FilterBar filters={filters} setFilters={setFilters} />
      {isLoading ? (
        <JobsSkeleton />
      ) : isError || !data ? (
        <div
          role="alert"
          className="flex items-center justify-between rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm"
        >
          <span className="text-destructive">
            {t("load_failed")}
            {error?.message ? (
              <span className="ml-2 text-xs opacity-70">{error.message}</span>
            ) : null}
          </span>
          <button
            type="button"
            onClick={() => void refetch()}
            disabled={isFetching}
            className="rounded border border-destructive/40 px-2 py-0.5 text-xs text-destructive hover:bg-destructive/10 disabled:opacity-50"
          >
            {isFetching ? "…" : t("retry")}
          </button>
        </div>
      ) : data.jobs.length === 0 ? (
        <p className="rounded-md border border-border px-3 py-6 text-center text-sm text-muted-foreground">
          {t("empty_state")}
        </p>
      ) : (
        <>
          <div className="overflow-x-auto rounded-md border border-border">
            <table className="w-full text-sm">
              <thead className="bg-muted/40 text-left text-xs uppercase text-muted-foreground">
                <tr>
                  <th className="px-3 py-2">{t("column_role")}</th>
                  <th className="px-3 py-2">{t("column_company")}</th>
                  <th className="px-3 py-2">{t("column_source")}</th>
                  <th className="px-3 py-2">{t("column_work_type")}</th>
                  <th className="px-3 py-2">{t("column_posted")}</th>
                  <th className="px-3 py-2 text-right">{t("column_scored_users")}</th>
                  <th className="px-3 py-2 text-right">{t("column_max_score")}</th>
                  <th className="px-3 py-2 text-right">{t("column_avg_score")}</th>
                  <th className="px-3 py-2"></th>
                </tr>
              </thead>
              <tbody>
                {data.jobs.map((row) => (
                  <JobRow
                    key={row.id}
                    row={row}
                    onView={() => setDrawerJobId(row.id)}
                  />
                ))}
              </tbody>
            </table>
          </div>
          <div className="flex items-center justify-between text-xs text-muted-foreground">
            <span>
              {t("page", { page: pageNumber, count: data.jobs.length })}
            </span>
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() =>
                  setFilters((f) => ({
                    ...f,
                    offset: Math.max(0, (f.offset ?? 0) - PAGE_SIZE),
                  }))
                }
                disabled={!canPrev || isFetching}
                className="rounded border border-border px-2 py-0.5 hover:bg-accent disabled:opacity-40"
              >
                {t("prev")}
              </button>
              <button
                type="button"
                onClick={() =>
                  setFilters((f) => ({
                    ...f,
                    offset: (f.offset ?? 0) + PAGE_SIZE,
                  }))
                }
                disabled={!canNext || isFetching}
                className="rounded border border-border px-2 py-0.5 hover:bg-accent disabled:opacity-40"
              >
                {t("next")}
              </button>
            </div>
          </div>
        </>
      )}
      {drawerJobId != null ? (
        <ScoresDrawer
          jobId={drawerJobId}
          onClose={() => setDrawerJobId(null)}
        />
      ) : null}
    </section>
  );
}

function FilterBar({
  filters,
  setFilters,
}: {
  filters: AdminJobsBrowseFilters;
  setFilters: React.Dispatch<React.SetStateAction<AdminJobsBrowseFilters>>;
}): React.ReactElement {
  const t = useTranslations("admin.jobs_browser");
  return (
    <div className="flex flex-wrap items-center gap-2">
      <input
        type="search"
        value={filters.q ?? ""}
        onChange={(e) =>
          setFilters((f) => ({ ...f, q: e.target.value || undefined }))
        }
        placeholder={t("search_placeholder")}
        className="h-8 min-w-[18rem] rounded-md border border-border bg-background px-2 text-sm"
      />
      <input
        type="text"
        value={filters.source ?? ""}
        onChange={(e) =>
          setFilters((f) => ({ ...f, source: e.target.value || undefined }))
        }
        placeholder={t("filter_source_any")}
        aria-label={t("filter_source_label")}
        className="h-8 w-32 rounded-md border border-border bg-background px-2 text-sm"
      />
      <select
        value={filters.workType ?? ""}
        onChange={(e) =>
          setFilters((f) => ({ ...f, workType: e.target.value || undefined }))
        }
        className="h-8 rounded-md border border-border bg-background px-2 text-sm"
        aria-label={t("filter_work_type_label")}
      >
        <option value="">{t("filter_work_type_any")}</option>
        {WORK_TYPE_OPTIONS.map((wt) => (
          <option key={wt} value={wt}>
            {wt}
          </option>
        ))}
      </select>
      <select
        value={filters.postedWithin ?? ""}
        onChange={(e) =>
          setFilters((f) => ({
            ...f,
            postedWithin:
              (e.target.value as "24h" | "7d" | "30d" | "") || undefined,
          }))
        }
        className="h-8 rounded-md border border-border bg-background px-2 text-sm"
        aria-label={t("filter_posted_within_label")}
      >
        <option value="">{t("filter_posted_within_any")}</option>
        {POSTED_WITHIN_OPTIONS.map((pw) => (
          <option key={pw} value={pw}>
            {t(`filter_posted_${pw}` as const)}
          </option>
        ))}
      </select>
      <input
        type="number"
        min={0}
        max={100}
        value={filters.minScore ?? ""}
        onChange={(e) =>
          setFilters((f) => ({
            ...f,
            minScore: e.target.value === "" ? undefined : Number(e.target.value),
          }))
        }
        placeholder={t("filter_min_score")}
        aria-label={t("filter_min_score")}
        className="h-8 w-20 rounded-md border border-border bg-background px-2 text-sm"
      />
      <input
        type="number"
        min={0}
        max={100}
        value={filters.maxScore ?? ""}
        onChange={(e) =>
          setFilters((f) => ({
            ...f,
            maxScore: e.target.value === "" ? undefined : Number(e.target.value),
          }))
        }
        placeholder={t("filter_max_score")}
        aria-label={t("filter_max_score")}
        className="h-8 w-20 rounded-md border border-border bg-background px-2 text-sm"
      />
      <select
        value={filters.sort ?? "posting_date_desc"}
        onChange={(e) =>
          setFilters((f) => ({ ...f, sort: e.target.value }))
        }
        className="h-8 rounded-md border border-border bg-background px-2 text-sm"
        aria-label={t("sort_label")}
      >
        {SORT_OPTIONS.map((s) => (
          <option key={s} value={s}>
            {t(`sort_${s}` as const)}
          </option>
        ))}
      </select>
    </div>
  );
}

function JobRow({
  row,
  onView,
}: {
  row: AdminJobRow;
  onView: () => void;
}): React.ReactElement {
  const t = useTranslations("admin.jobs_browser");
  return (
    <tr className="border-t border-border hover:bg-muted/20">
      <td className="px-3 py-2">
        <a
          href={row.job_posting_url}
          target="_blank"
          rel="noreferrer"
          className="hover:underline"
        >
          {row.role_title}
        </a>
      </td>
      <td className="px-3 py-2">{row.company_title}</td>
      <td className="px-3 py-2 text-xs text-muted-foreground">{row.source}</td>
      <td className="px-3 py-2 text-xs">{row.work_type}</td>
      <td className="px-3 py-2 text-xs">{fmtDate(row.posting_date)}</td>
      <td className="px-3 py-2 text-right tabular-nums">{row.scored_users}</td>
      <td className="px-3 py-2 text-right tabular-nums">
        {fmtScore(row.max_unified_score)}
      </td>
      <td className="px-3 py-2 text-right tabular-nums">
        {fmtScore(row.avg_unified_score)}
      </td>
      <td className="px-3 py-2 text-right">
        <button
          type="button"
          onClick={onView}
          className="rounded border border-border px-2 py-0.5 text-xs hover:bg-accent"
        >
          {t("action_view_scores")}
        </button>
      </td>
    </tr>
  );
}

function JobsSkeleton(): React.ReactElement {
  return (
    <div className="overflow-hidden rounded-md border border-border">
      <div className="space-y-2 p-3">
        {Array.from({ length: 6 }).map((_, i) => (
          <div
            key={i}
            className="h-4 w-full animate-pulse rounded bg-muted/60"
          />
        ))}
      </div>
    </div>
  );
}

function ScoresDrawer({
  jobId,
  onClose,
}: {
  jobId: number;
  onClose: () => void;
}): React.ReactElement {
  const t = useTranslations("admin.jobs_browser");
  const { data, isLoading, isError } = useAdminJobScores(jobId);
  return (
    <>
      <button
        type="button"
        aria-hidden
        tabIndex={-1}
        onClick={onClose}
        className="fixed inset-0 z-30 bg-black/40"
      />
      <aside
        role="dialog"
        aria-modal="true"
        aria-label={t("drawer_title")}
        className="fixed inset-y-0 end-0 z-40 flex w-full max-w-md flex-col border-s border-border bg-background shadow-2xl"
      >
        <header className="flex items-center justify-between border-b border-border px-4 py-3">
          <div>
            <h3 className="text-sm font-medium">{t("drawer_title")}</h3>
            {data ? (
              <p className="text-xs text-muted-foreground">
                {data.role_title} · {data.company_title}
              </p>
            ) : null}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label={t("drawer_close")}
            className="rounded border border-border px-2 py-0.5 text-xs hover:bg-accent"
          >
            {t("drawer_close")}
          </button>
        </header>
        <div className="flex-1 overflow-y-auto p-4 text-sm">
          {isLoading ? (
            <ul className="space-y-2">
              {Array.from({ length: 4 }).map((_, i) => (
                <li
                  key={i}
                  className="h-10 w-full animate-pulse rounded bg-muted/60"
                />
              ))}
            </ul>
          ) : isError || !data ? (
            <p className="text-destructive">{t("load_failed")}</p>
          ) : data.scores.length === 0 ? (
            <p className="text-muted-foreground">{t("drawer_no_scores")}</p>
          ) : (
            <ul className="space-y-2">
              {data.scores.map((s) => (
                <ScoreRow key={s.user_id} row={s} />
              ))}
            </ul>
          )}
        </div>
      </aside>
    </>
  );
}

function ScoreRow({ row }: { row: AdminJobScoreRow }): React.ReactElement {
  const t = useTranslations("admin.jobs_browser");
  const origin = row.score_origin ?? "native";
  const originLabel = origin.startsWith("copied_from_")
    ? t("drawer_score_origin_copy")
    : t("drawer_score_origin_native");
  return (
    <li className="rounded-md border border-border p-2">
      <div className="flex items-baseline justify-between gap-2">
        <span className="font-mono text-xs">{row.email}</span>
        <span className="rounded bg-muted px-1.5 text-[10px] uppercase">
          {row.plan}
        </span>
      </div>
      <div className="mt-1 grid grid-cols-3 gap-2 text-xs tabular-nums">
        <span>
          unified&nbsp;
          <strong>{fmtScore(row.unified_score)}</strong>
        </span>
        <span>
          match&nbsp;<strong>{fmtScore(row.match_score)}</strong>
        </span>
        <span className="text-muted-foreground">{fmtDate(row.scored_at)}</span>
      </div>
      <p className="mt-1 text-[10px] text-muted-foreground">
        {originLabel}
        {row.user_action ? ` · ${row.user_action}` : ""}
        {row.is_archived ? " · archived" : ""}
      </p>
    </li>
  );
}
