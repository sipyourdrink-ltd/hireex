/* MT-19 + MT-809: invitations table with status dropdown + re-invite.
 *
 * Status dropdown lets the operator pick:
 *   - Pending (default) / Approved / Rejected / Spam / Revoked
 *   - History (rejected ∪ spam ∪ deleted-from-audit)
 *   - All (every status)
 *
 * For History/All views, rows that are NOT currently ``pending``
 * (rejected / spam / revoked / deleted) get a checkbox + a "Re-invite
 * selected" button at the table top. Re-invite POSTs to the existing
 * ``POST /admin/invitations/invite`` endpoint per email with
 * ``send_now=true``; a sequential loop on the client paces the call
 * volume so a 100-row pick does not hammer GoTrue.
 *
 * Hard-deleted rows (synthetic ``status='deleted'``, ``id=null``) are
 * read-only — only Re-invite is exposed for them since the original
 * ``pending_invitations`` row is gone.
 *
 * MT-361: every action mutation fires a Sonner toast on
 * success/failure (see ``web/src/lib/admin.ts``); the row state
 * change after invalidation looks identical to a no-op without that.
 */
"use client";

import { useTranslations } from "next-intl";
import { useState } from "react";

import {
  type Invitation,
  type InvitationStatusFilter,
  useApproveInvitation,
  useBulkApprove,
  useDeleteInvitation,
  useInvitations,
  useMarkSpam,
  useRejectInvitation,
  useReinviteSelected,
  useRevokeInvitation,
} from "@/lib/admin";

// MT-809: closed list of filter values exposed in the dropdown.
// ``revoked`` stays in the list for the operator who needs to find a
// specific revoked row; ``History`` covers the bulk re-invite use case.
const STATUS_OPTIONS: InvitationStatusFilter[] = [
  "pending",
  "approved",
  "rejected",
  "spam",
  "revoked",
  "history",
  "all",
];

// Statuses for which a row is actionable as a re-invite target — i.e.
// not currently ``pending`` (already in flight) and has a usable
// email. ``deleted`` synthetic rows from the audit UNION qualify too,
// since the email is the stable key.
const REINVITABLE_STATUSES: ReadonlySet<string> = new Set([
  "rejected",
  "spam",
  "revoked",
  "deleted",
]);

// MT-809: stable key for selection sets — synthetic ``deleted`` rows
// have a ``null`` ``id``, so we fall back to the email which is the
// row's only identity-bearing column on those rows.
function rowKey(row: Invitation): string {
  return row.id ?? `email:${row.email}`;
}

export function InvitationsTable(): React.ReactElement {
  const t = useTranslations("admin.invitations");
  const tErr = useTranslations("admin.errors");
  const [statusFilter, setStatusFilter] = useState<InvitationStatusFilter>(
    "pending",
  );
  const { data, isLoading, isError, error, refetch, isFetching } =
    useInvitations(statusFilter);
  const bulkApprove = useBulkApprove();
  const reinvite = useReinviteSelected();
  const [selected, setSelected] = useState<Set<string>>(new Set());

  if (isLoading) {
    return (
      <div className="space-y-2 rounded-md border border-border p-3">
        {Array.from({ length: 4 }).map((_, i) => (
          <div
            key={i}
            className="h-4 w-full animate-pulse rounded bg-muted/60"
          />
        ))}
      </div>
    );
  }
  if (isError || !data) {
    return (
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
    );
  }
  const list = data.invitations;
  // MT-809: which rows in the current view are eligible for re-invite?
  const reinvitable = list.filter((row) =>
    REINVITABLE_STATUSES.has(row.status),
  );
  const showsReinviteUi =
    (statusFilter === "history" || statusFilter === "all" ||
      statusFilter === "rejected" || statusFilter === "spam" ||
      statusFilter === "revoked") &&
    reinvitable.length > 0;
  const allReinvitableSelected =
    reinvitable.length > 0 &&
    reinvitable.every((row) => selected.has(rowKey(row)));
  // Pending rows in pending filter — bulk-send affordance.
  const allPendingSelected =
    statusFilter === "pending" &&
    list.length > 0 &&
    list.every((row) => row.id !== null && selected.has(row.id));

  function changeFilter(next: InvitationStatusFilter) {
    setStatusFilter(next);
    setSelected(new Set());
  }

  function togglePendingAll() {
    if (statusFilter !== "pending") return;
    setSelected(
      allPendingSelected
        ? new Set()
        : new Set(list.map((r) => r.id!).filter((id): id is string => Boolean(id))),
    );
  }
  function toggleReinvitableAll() {
    setSelected(
      allReinvitableSelected
        ? new Set()
        : new Set(reinvitable.map(rowKey)),
    );
  }
  function toggleOne(key: string) {
    const next = new Set(selected);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    setSelected(next);
  }

  function fireReinvite() {
    // Map back from the selection keys to emails — the Re-invite
    // endpoint only needs emails (the upsert helper does the right
    // thing per Postgres partial-unique-index semantics).
    const selectedEmails = list
      .filter((row) => selected.has(rowKey(row)))
      .map((row) => row.email);
    if (selectedEmails.length === 0) return;
    if (!window.confirm(t("confirm_reinvite", { count: selectedEmails.length }))) {
      return;
    }
    reinvite.mutate({ emails: selectedEmails });
    setSelected(new Set());
  }

  return (
    <section className="space-y-3">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-3">
          <h2 className="text-lg font-medium">{t("title")}</h2>
          <label className="sr-only" htmlFor="invitations-status-filter">
            {t("filter_label")}
          </label>
          <select
            id="invitations-status-filter"
            value={statusFilter}
            onChange={(e) =>
              changeFilter(e.target.value as InvitationStatusFilter)
            }
            className="rounded-md border border-border bg-background px-2 py-1 text-xs"
          >
            {STATUS_OPTIONS.map((opt) => (
              <option key={opt} value={opt}>
                {t(`filter_${opt}`)}
              </option>
            ))}
          </select>
        </div>
        <div className="flex flex-wrap gap-2">
          {statusFilter === "pending" && (
            <>
              <button
                type="button"
                onClick={() =>
                  bulkApprove.mutate({ email_ids: Array.from(selected) })
                }
                disabled={selected.size === 0 || bulkApprove.isPending}
                className="rounded border border-border px-2 py-1 text-xs hover:bg-accent disabled:opacity-50"
              >
                {t("action_bulk_send")}
              </button>
              <button
                type="button"
                onClick={() => {
                  if (window.confirm(t("bulk_pending_warning"))) {
                    bulkApprove.mutate({ all_pending: true });
                  }
                }}
                disabled={bulkApprove.isPending}
                className="rounded border border-border px-2 py-1 text-xs hover:bg-accent disabled:opacity-50"
              >
                {t("action_bulk_send_all")}
              </button>
            </>
          )}
          {showsReinviteUi && (
            <button
              type="button"
              onClick={fireReinvite}
              disabled={selected.size === 0 || reinvite.isPending}
              className="rounded border border-border px-2 py-1 text-xs hover:bg-accent disabled:opacity-50"
            >
              {reinvite.isPending
                ? t("action_reinvite_pending")
                : t("action_reinvite_selected")}
            </button>
          )}
        </div>
      </header>

      {list.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t("empty_state")}</p>
      ) : (
        <div className="overflow-x-auto rounded-md border border-border">
          <table className="w-full text-sm">
            <thead className="bg-muted/40 text-left text-xs uppercase text-muted-foreground">
              <tr>
                {(statusFilter === "pending" || showsReinviteUi) && (
                  <th className="w-8 px-3 py-2">
                    <input
                      type="checkbox"
                      checked={
                        statusFilter === "pending"
                          ? allPendingSelected
                          : allReinvitableSelected
                      }
                      onChange={
                        statusFilter === "pending"
                          ? togglePendingAll
                          : toggleReinvitableAll
                      }
                      aria-label={t("select_all")}
                    />
                  </th>
                )}
                <th className="px-3 py-2">{t("column_email")}</th>
                <th className="px-3 py-2">{t("column_status")}</th>
                <th className="px-3 py-2">{t("column_requested_at")}</th>
                <th className="px-3 py-2">{t("column_referer")}</th>
                <th className="px-3 py-2">{t("column_note")}</th>
                <th className="px-3 py-2"></th>
              </tr>
            </thead>
            <tbody>
              {list.map((row) => (
                <InviteRow
                  key={rowKey(row)}
                  row={row}
                  statusFilter={statusFilter}
                  selectable={
                    statusFilter === "pending"
                      ? row.status === "pending" && row.id !== null
                      : REINVITABLE_STATUSES.has(row.status)
                  }
                  selected={selected.has(rowKey(row))}
                  onToggle={() => toggleOne(rowKey(row))}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function InviteRow({
  row,
  statusFilter,
  selectable,
  selected,
  onToggle,
}: {
  row: Invitation;
  statusFilter: InvitationStatusFilter;
  selectable: boolean;
  selected: boolean;
  onToggle: () => void;
}) {
  const t = useTranslations("admin.invitations");
  const approve = useApproveInvitation();
  const reject = useRejectInvitation();
  const spam = useMarkSpam();
  const revoke = useRevokeInvitation();
  const del = useDeleteInvitation();

  // MT-809: per-row action affordances. Pending rows show send /
  // reject / spam / delete; approved rows show revoke; everything
  // else (rejected / spam / revoked / deleted) is read-only — the
  // re-invite path is the table-top bulk button.
  const canSend = row.status === "pending" && row.id !== null;
  const canRevoke = row.status === "approved" && row.id !== null;
  const isReadOnlyHistorical = !canSend && !canRevoke;

  const showCheckbox =
    selectable &&
    (statusFilter === "pending" ||
      statusFilter === "history" ||
      statusFilter === "all" ||
      statusFilter === "rejected" ||
      statusFilter === "spam" ||
      statusFilter === "revoked");

  return (
    <tr className="border-t border-border hover:bg-muted/20">
      {(statusFilter === "pending" ||
        statusFilter === "history" ||
        statusFilter === "all" ||
        statusFilter === "rejected" ||
        statusFilter === "spam" ||
        statusFilter === "revoked") && (
        <td className="px-3 py-2">
          {showCheckbox ? (
            <input type="checkbox" checked={selected} onChange={onToggle} />
          ) : null}
        </td>
      )}
      <td className="px-3 py-2 font-mono text-xs">{row.email}</td>
      <td className="px-3 py-2 text-xs">
        <span
          className={
            row.status === "pending"
              ? "rounded bg-amber-500/10 px-1.5 py-0.5 text-amber-700 dark:text-amber-400"
              : row.status === "approved"
                ? "rounded bg-green-500/10 px-1.5 py-0.5 text-green-700 dark:text-green-400"
                : row.status === "deleted"
                  ? "rounded bg-muted px-1.5 py-0.5 text-muted-foreground line-through"
                  : "rounded bg-muted px-1.5 py-0.5 text-muted-foreground"
          }
        >
          {t(`status_${row.status}`)}
        </span>
      </td>
      <td className="px-3 py-2 text-xs text-muted-foreground">
        {row.requested_at?.slice(0, 16).replace("T", " ")}
      </td>
      <td className="px-3 py-2 text-xs text-muted-foreground">
        {row.referer ?? "—"}
      </td>
      <td className="px-3 py-2 text-xs text-muted-foreground">
        {row.note ?? "—"}
      </td>
      <td className="px-3 py-2 text-right">
        <div className="flex justify-end gap-2">
          {canSend && (
            <>
              <button
                type="button"
                onClick={() => approve.mutate(row.id!)}
                disabled={approve.isPending}
                className="rounded border border-border px-2 py-0.5 text-xs hover:bg-accent disabled:opacity-50"
              >
                {t("action_send")}
              </button>
              <button
                type="button"
                onClick={() => reject.mutate({ id: row.id! })}
                className="rounded border border-border px-2 py-0.5 text-xs hover:bg-accent"
              >
                {t("action_reject")}
              </button>
              <button
                type="button"
                onClick={() => spam.mutate(row.id!)}
                className="rounded border border-border px-2 py-0.5 text-xs text-muted-foreground hover:bg-accent"
              >
                {t("action_spam")}
              </button>
              <button
                type="button"
                onClick={() => {
                  if (window.confirm(t("confirm_delete"))) {
                    del.mutate(row.id!);
                  }
                }}
                disabled={del.isPending}
                className="rounded border border-destructive/40 px-2 py-0.5 text-xs text-destructive hover:bg-destructive/10 disabled:opacity-50"
              >
                {t("action_delete")}
              </button>
            </>
          )}
          {canRevoke && (
            <button
              type="button"
              onClick={() => {
                if (window.confirm(t("confirm_revoke"))) {
                  revoke.mutate(row.id!);
                }
              }}
              disabled={revoke.isPending}
              className="rounded border border-destructive/40 px-2 py-0.5 text-xs text-destructive hover:bg-destructive/10 disabled:opacity-50"
            >
              {t("action_revoke")}
            </button>
          )}
          {isReadOnlyHistorical && (
            <span className="text-[10px] uppercase tracking-wide text-muted-foreground">
              {t("readonly_history_marker")}
            </span>
          )}
        </div>
      </td>
    </tr>
  );
}
