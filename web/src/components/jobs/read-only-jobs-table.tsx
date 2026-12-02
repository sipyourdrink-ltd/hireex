"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import type { ColumnDef } from "@tanstack/react-table";
import { Archive, CheckCircle2, XCircle, type LucideIcon } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { EmptyState } from "@/components/empty-state";
import { JobDrawer } from "@/components/jobs/job-drawer";
import { ScoreBadge } from "@/components/jobs/score-badge";
import { UserActionBadge } from "@/components/jobs/user-action-badge";
import { DataTable } from "@/components/ui/data-table";
import { listJobs, unarchiveJob, type Job, type JobAction } from "@/lib/api";

// Shared Intl.RelativeTimeFormat instance for the optional Posted /
// Collected columns below. Mirrors the helper in jobs-page-client.tsx so
// /applied / /skipped / /archived surfaces read the dates the same way.
const RTF = new Intl.RelativeTimeFormat(undefined, { style: "short", numeric: "auto" });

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

const columns: ColumnDef<Job>[] = [
  {
    accessorKey: "final_score",
    header: "Score",
    cell: ({ row }) => (
      <ScoreBadge score={row.original.final_score} job={row.original} />
    ),
  },
  { accessorKey: "role_title", header: "Title" },
  { accessorKey: "company_title", header: "Company" },
  { accessorKey: "role_location", header: "Location" },
  { accessorKey: "work_type", header: "Mode" },
  { accessorKey: "salary", header: "Salary" },
  {
    accessorKey: "user_action",
    header: "Action",
    cell: ({ row }) => <UserActionBadge action={row.original.user_action} />,
  },
  { accessorKey: "user_action_ts", header: "When" },
  // Optional Posted / Collected columns (hidden by default, surface via
  // the column-visibility menu). Same affordance as /jobs so operators
  // can answer "when did this appear?" on the triaged surfaces too.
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

interface ReadOnlyJobsTableProps {
  /** When set, filters rows to the matching ``user_action``. Mutually
   *  exclusive with ``isArchived``; pass ``undefined`` on the Archived
   *  page so rows show regardless of which action preceded archival. */
  action?: JobAction;
  /** When true, filters rows to ``is_archived=TRUE`` and drops the action
   *  filter. Used by the /archived page. */
  isArchived?: boolean;
  title: string;
  /** Sort token passed straight to the backend. Defaults to newest first
   *  by the relevant timestamp. */
  sort?: string;
  /** Icon + copy used by the empty state. */
  emptyIcon?: LucideIcon;
  emptyTitle?: string;
  emptyDescription?: string;
}

export function ReadOnlyJobsTable({
  action,
  isArchived,
  title,
  sort = "-user_action_ts",
  emptyIcon,
  emptyTitle,
  emptyDescription,
}: ReadOnlyJobsTableProps) {
  const qc = useQueryClient();
  const [selected, setSelected] = useState<Job | null>(null);

  const queryKey = isArchived ? ["jobs", "archived"] : ["jobs", action ?? "all"];

  const { data, isLoading, isError, error } = useQuery({
    queryKey,
    queryFn: () =>
      listJobs({
        limit: 200,
        sort,
        ...(isArchived ? { is_archived: true } : {}),
        ...(action ? { action } : {}),
      }),
  });

  const items = data?.items ?? [];
  const showEmptyState = !isLoading && !isError && items.length === 0;

  const defaultIcon: LucideIcon =
    emptyIcon ??
    (isArchived ? Archive : action === "applied" ? CheckCircle2 : XCircle);
  const defaultTitle =
    emptyTitle ??
    (isArchived
      ? "No archived jobs yet"
      : action === "applied"
        ? "No applied jobs yet"
        : "No skipped jobs yet");
  const defaultDescription =
    emptyDescription ??
    (isArchived
      ? "Jobs you archive disappear from /jobs and show up here."
      : action === "applied"
        ? "Jobs you mark as applied will show up here."
        : "Jobs you skip will show up here so you can review later.");

  const contextMenuActions = isArchived
    ? (row: Job) => [
        {
          label: "Unarchive",
          onClick: () => {
            unarchiveJob(row.id)
              .then(() => {
                toast.success("Unarchived");
                qc.invalidateQueries({ queryKey: ["jobs"] });
              })
              .catch((err: unknown) =>
                toast.error(err instanceof Error ? err.message : "Unarchive failed"),
              );
          },
        },
      ]
    : undefined;

  return (
    <div className="grid gap-4">
      <h1 className="text-lg font-semibold">{title}</h1>
      {isError && (
        <div className="rounded border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
          {error instanceof Error ? error.message : "Failed to load jobs"}
        </div>
      )}
      {showEmptyState ? (
        <EmptyState
          icon={defaultIcon}
          title={defaultTitle}
          description={defaultDescription}
        />
      ) : (
        <DataTable
          data={items}
          columns={columns}
          isLoading={isLoading}
          // Posting and collection timestamps ship hidden on the
          // read-only surfaces too — operators flip them on from the
          // Columns menu when they need the triage-order context.
          defaultColumnVisibility={{
            posting_date: false,
            collection_date: false,
          }}
          onRowClick={(row) => setSelected(row)}
          enableRowSelection={false}
          contextMenuActions={contextMenuActions}
        />
      )}
      <JobDrawer job={selected} onClose={() => setSelected(null)} />
    </div>
  );
}
