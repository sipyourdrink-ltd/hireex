/* MT-871 — Last-N runs panel for the Ops tab.
 *
 * Hits ``GET /admin/ops/runs`` (default limit 10). Auto-refreshes every
 * 15 s so the audit row of a fresh trigger lands without manual reload.
 * Status badge maps the tri-state ``ok`` column:
 *
 *   ok=true     → "ok"        (emerald)
 *   ok=false    → "failed"    (destructive)
 *   ok=null     → "running"   (amber) — row was opened but not closed
 *
 * Pre-MT-574 ``ok=null`` could mean "scheduler wedged"; the per-minute
 * heartbeat job now keeps the table honest and a stuck row is a real
 * signal worth surfacing in red on the panel side.
 *
 * MT-957: rows are clickable; opening a row mounts ``OpsLogsDrawer``
 * scoped to the run id. For in-flight runs the drawer subscribes to
 * the SSE log stream; for finished runs it just renders the captured
 * tail of ``maintenance_run_log``.
 */
"use client";

import { useState } from "react";

import { Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";

import { OpsLogsDrawer } from "@/components/ops/ops-logs-drawer";
import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { useOpsRuns, type OpsRun } from "@/lib/admin-ops";

function formatTs(iso: string | null): string {
  if (!iso) return "—";
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return iso;
  return new Date(t).toLocaleString();
}

function durationMs(run: OpsRun): string {
  if (!run.finished_at) return "—";
  const start = Date.parse(run.started_at);
  const end = Date.parse(run.finished_at);
  if (!Number.isFinite(start) || !Number.isFinite(end)) return "—";
  const ms = end - start;
  if (ms < 1000) return `${ms} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  return `${(ms / 60_000).toFixed(1)} min`;
}

function StatusBadge({ ok }: { ok: boolean | null }): React.ReactElement {
  const t = useTranslations("admin.ops");
  if (ok === true) {
    return (
      <Badge className="bg-emerald-600/15 text-emerald-700 ring-1 ring-emerald-600/30">
        {t("status_ok")}
      </Badge>
    );
  }
  if (ok === false) {
    return <Badge variant="destructive">{t("status_failed")}</Badge>;
  }
  return (
    <Badge className="bg-amber-400/15 text-amber-700 ring-1 ring-amber-400/40">
      {t("status_running")}
    </Badge>
  );
}

export function RunsPanel(): React.ReactElement {
  const { data, isLoading, isError } = useOpsRuns({ limit: 10 });
  const t = useTranslations("admin.ops");

  // MT-957: drawer state lives at the panel level so closing/opening
  // the same run id resets the SSE generator inside the drawer.
  const [drawerRun, setDrawerRun] = useState<OpsRun | null>(null);

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">{t("runs_title")}</CardTitle>
        <CardDescription>{t("runs_subtitle")}</CardDescription>
      </CardHeader>
      <CardContent>
        {isLoading && (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="size-3 animate-spin" />
            {t("runs_loading")}
          </div>
        )}
        {isError && (
          <p className="text-sm text-destructive">{t("runs_load_failed")}</p>
        )}
        {data && data.length === 0 && (
          <p className="text-sm text-muted-foreground">{t("runs_empty")}</p>
        )}
        {data && data.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-xs uppercase tracking-wide text-muted-foreground">
                <tr>
                  <th className="px-2 py-2 text-left font-medium">{t("runs_col_job")}</th>
                  <th className="px-2 py-2 text-left font-medium">{t("runs_col_status")}</th>
                  <th className="px-2 py-2 text-left font-medium">{t("runs_col_started")}</th>
                  <th className="px-2 py-2 text-right font-medium">{t("runs_col_duration")}</th>
                  <th className="px-2 py-2 text-right font-medium">{t("runs_col_rows")}</th>
                  <th className="px-2 py-2 text-left font-medium">{t("runs_col_error")}</th>
                </tr>
              </thead>
              <tbody>
                {data.map((run) => (
                  <tr
                    key={run.id}
                    className="border-t border-border cursor-pointer hover:bg-muted/40"
                    onClick={() => {
                      setDrawerRun(run);
                    }}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        setDrawerRun(run);
                      }
                    }}
                    tabIndex={0}
                    aria-label={`Open log drawer for ${run.name} run ${run.id}`}
                  >
                    <td className="px-2 py-2 font-mono text-xs">{run.name}</td>
                    <td className="px-2 py-2">
                      <StatusBadge ok={run.ok} />
                    </td>
                    <td className="px-2 py-2 tabular-nums text-xs text-muted-foreground">
                      {formatTs(run.started_at)}
                    </td>
                    <td className="px-2 py-2 text-right tabular-nums text-xs">
                      {durationMs(run)}
                    </td>
                    <td className="px-2 py-2 text-right tabular-nums text-xs">
                      {run.rows_touched}
                    </td>
                    <td
                      className="px-2 py-2 text-xs text-destructive max-w-[24ch] truncate"
                      title={run.error ?? undefined}
                    >
                      {run.error ?? ""}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <OpsLogsDrawer
          open={drawerRun !== null}
          onOpenChange={(open) => {
            if (!open) setDrawerRun(null);
          }}
          runId={drawerRun?.id ?? null}
          jobName={drawerRun?.name ?? null}
          finishedAt={drawerRun?.finished_at ?? null}
        />
      </CardContent>
    </Card>
  );
}
