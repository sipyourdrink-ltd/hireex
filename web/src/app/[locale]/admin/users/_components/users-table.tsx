/* Tight Apple-style table — no shadcn modal-mania. Per-row actions are
 * inline icons; destructive ones (soft-delete) ask for confirm via a
 * tiny `window.confirm` rather than a 100-line dialog.
 *
 * MT-362: load failures used to render a single line of "Could not
 * load." with no recourse — operators saw the page chrome plus three
 * dots forever when the GET 5xx'd silently. The table now surfaces an
 * explicit "Couldn't load — retry" panel that calls `refetch()` on
 * tap, AND swaps the literal `…` placeholder for a skeleton row so a
 * slow API doesn't look identical to a stuck one. The empty-state
 * branch ("no rows match the filter") is also distinct from the
 * load-failure branch so the operator knows whether to retry or
 * change the filter.
 */
"use client";

import { useTranslations } from "next-intl";
import { useEffect, useState } from "react";

import { InfoChip } from "@/components/admin/InfoChip";
import {
  type AdminUserRow,
  useAdminUsers,
  useImpersonateUser,
  useSoftDeleteUser,
  useUserAction,
} from "@/lib/admin";

const PAGE_SIZE = 50;

function fmtCents(cents: number): string {
  return `$${(cents / 100).toFixed(2)}`;
}

function fmtDate(iso: string | null): string {
  if (!iso) return "—";
  return iso.slice(0, 10);
}

export function UsersTable(): React.ReactElement {
  const t = useTranslations("admin.users");
  const tErr = useTranslations("admin.errors");
  const [q, setQ] = useState("");
  const [plan, setPlan] = useState("");
  const [offset, setOffset] = useState(0);

  // MT-627: a filter change resets the offset so the operator never
  // lands on a phantom "page 3 of 1" after narrowing the result set.
  useEffect(() => {
    setOffset(0);
  }, [q, plan]);

  const { data, isLoading, isError, error, refetch, isFetching } = useAdminUsers({
    q: q || undefined,
    plan: plan || undefined,
    onlyActive: true,
    limit: PAGE_SIZE,
    offset,
  });

  const pageNumber = Math.floor(offset / PAGE_SIZE) + 1;
  const hasMore = data?.has_more ?? false;
  const canPrev = offset > 0;
  const canNext = hasMore;

  return (
    <section className="space-y-4">
      <header className="flex items-baseline justify-between">
        <h2 className="text-lg font-medium">{t("title")}</h2>
      </header>
      <div className="flex flex-wrap gap-2">
        <input
          type="search"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder={t("search_placeholder")}
          className="h-8 min-w-[18rem] rounded-md border border-border bg-background px-2 text-sm"
        />
        <select
          value={plan}
          onChange={(e) => setPlan(e.target.value)}
          className="h-8 rounded-md border border-border bg-background px-2 text-sm"
          aria-label={t("filter_plan_label")}
        >
          <option value="">{t("filter_plan_any")}</option>
          <option value="free">free</option>
          <option value="plus">plus</option>
          <option value="pro">pro</option>
        </select>
      </div>
      {isLoading ? (
        <UsersSkeleton />
      ) : isError || !data ? (
        <div
          role="alert"
          className="flex items-center justify-between rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm"
        >
          <span className="text-destructive">
            {tErr("load_failed")}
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
            {isFetching ? "…" : "Retry"}
          </button>
        </div>
      ) : data.users.length === 0 ? (
        <p className="rounded-md border border-border px-3 py-6 text-center text-sm text-muted-foreground">
          No users matching this filter.
        </p>
      ) : (
        <>
          <div className="overflow-x-auto rounded-md border border-border">
            <table className="w-full text-sm">
              <thead className="bg-muted/40 text-left text-xs uppercase text-muted-foreground">
                <tr>
                  <th className="px-3 py-2">{t("column_email")}</th>
                  <th className="px-3 py-2">{t("column_plan")}</th>
                  <th className="px-3 py-2">{t("column_created_at")}</th>
                  <th className="px-3 py-2">{t("column_last_active_at")}</th>
                  <th className="px-3 py-2 text-right">
                    {t("column_wallet")}
                    <InfoChip id="users.reset_wallet" side="bottom" />
                  </th>
                  <th className="px-3 py-2 text-right">{t("column_total_spend")}</th>
                  <th className="px-3 py-2 text-right">{t("column_agent_runs_7d")}</th>
                  <th className="px-3 py-2"></th>
                </tr>
              </thead>
              <tbody>
                {data.users.map((u) => (
                  <UserRow key={u.id} row={u} />
                ))}
              </tbody>
            </table>
          </div>
          {/* MT-627: pagination controls. ``has_more`` is server-supplied
              so the operator can walk past row 50 (prod has ~150 users
              and the previous UI capped them at the first page). */}
          <div className="flex items-center justify-between text-xs text-muted-foreground">
            <span>
              Page {pageNumber} · showing {data.users.length} row
              {data.users.length === 1 ? "" : "s"}
            </span>
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => setOffset((o) => Math.max(0, o - PAGE_SIZE))}
                disabled={!canPrev || isFetching}
                className="rounded border border-border px-2 py-0.5 hover:bg-accent disabled:opacity-40"
              >
                Prev
              </button>
              <button
                type="button"
                onClick={() => setOffset((o) => o + PAGE_SIZE)}
                disabled={!canNext || isFetching}
                className="rounded border border-border px-2 py-0.5 hover:bg-accent disabled:opacity-40"
              >
                Next
              </button>
            </div>
          </div>
        </>
      )}
    </section>
  );
}

function UsersSkeleton(): React.ReactElement {
  // MT-362: subtle pulse-line skeleton — visibly distinct from the
  // previous `…` placeholder so an operator on a slow connection can
  // tell "still loading" from "stuck forever".
  return (
    <div className="overflow-hidden rounded-md border border-border">
      <div className="space-y-2 p-3">
        {Array.from({ length: 5 }).map((_, i) => (
          <div
            key={i}
            className="h-4 w-full animate-pulse rounded bg-muted/60"
          />
        ))}
      </div>
    </div>
  );
}

function UserRow({ row }: { row: AdminUserRow }) {
  const t = useTranslations("admin.users");
  const action = useUserAction(row.id);
  const softDelete = useSoftDeleteUser(row.id);
  const impersonate = useImpersonateUser(row.id);

  return (
    <tr className="border-t border-border hover:bg-muted/20">
      <td className="px-3 py-2 font-mono text-xs">
        {row.email}
        {row.is_admin ? (
          <span className="ml-2 rounded bg-muted px-1.5 text-[10px] uppercase">
            admin
          </span>
        ) : null}
      </td>
      <td className="px-3 py-2">{row.plan}</td>
      <td className="px-3 py-2">{fmtDate(row.created_at)}</td>
      <td className="px-3 py-2">{fmtDate(row.last_active_at)}</td>
      <td className="px-3 py-2 text-right tabular-nums">
        {fmtCents(row.wallet_balance_cents)}
      </td>
      <td className="px-3 py-2 text-right tabular-nums">
        {fmtCents(row.total_spend_cents)}
      </td>
      <td className="px-3 py-2 text-right tabular-nums">{row.agent_runs_7d}</td>
      <td className="px-3 py-2 text-right">
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={() => action.mutate({ action: "magic-link" })}
            className="rounded border border-border px-2 py-0.5 text-xs hover:bg-accent"
          >
            {t("action_send_magic_link")}
          </button>
          <span className="inline-flex items-center">
            <button
              type="button"
              onClick={() => action.mutate({ action: "refresh-or-key" })}
              className="rounded border border-border px-2 py-0.5 text-xs hover:bg-accent"
            >
              {t("action_refresh_or_key")}
            </button>
            <InfoChip id="users.refresh_or_key" />
          </span>
          <span className="inline-flex items-center">
            <button
              type="button"
              onClick={() => {
                impersonate.mutate(undefined, {
                  onSuccess: () => { window.location.href = "/"; },
                });
              }}
              disabled={impersonate.isPending}
              className="rounded border border-amber-400/60 px-2 py-0.5 text-xs text-amber-700 hover:bg-amber-50 dark:text-amber-400 dark:hover:bg-amber-950/30 disabled:opacity-50"
            >
              {t("action_impersonate")}
            </button>
            <InfoChip id="users.impersonate" />
          </span>
          <button
            type="button"
            onClick={() => {
              if (window.confirm(t("confirm_destructive"))) {
                softDelete.mutate();
              }
            }}
            className="rounded border border-destructive/40 px-2 py-0.5 text-xs text-destructive hover:bg-destructive/10"
          >
            {t("action_soft_delete")}
          </button>
        </div>
      </td>
    </tr>
  );
}
