/* MT-871 — Admin "Ops" tab (MVP).
 *
 * Two stacked panels:
 *   1. Maintenance jobs catalogue (read-only) + per-row "Trigger now".
 *   2. Last 10 runs from ``maintenance_runs`` (auto-refresh every 15s).
 *
 * Cron editing is gated to a follow-up. SSE log streaming was scoped
 * out of the MVP — the audit row already carries enough state for the
 * panel to be useful.
 */
"use client";

import { useTranslations } from "next-intl";

import { OpsRunnerPanel } from "@/components/ops/ops-runner-panel";
import { RunsPanel } from "@/components/ops/runs-panel";

export default function AdminOpsPage(): React.ReactElement {
  const t = useTranslations("admin.ops");
  return (
    <div className="space-y-4">
      <header>
        <h2 className="text-lg font-medium">{t("title")}</h2>
        <p className="text-sm text-muted-foreground">{t("subtitle")}</p>
      </header>
      <OpsRunnerPanel />
      <RunsPanel />
    </div>
  );
}
