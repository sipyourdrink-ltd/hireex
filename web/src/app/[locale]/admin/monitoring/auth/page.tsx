/* /admin/monitoring/auth — auth-flow telemetry panel (T-509).
 *
 * Four cards stacked vertically:
 *   1. Replay button + sparkline (60-min trace counts).
 *   2. 24-h outcome rollup with per-bucket fail share.
 *   3. Alarm rules + last evaluation per rule.
 *   4. Last-50 traces table with drill-down on auth_trace_id.
 */
"use client";

import { useTranslations } from "next-intl";

import { AuthMonitoringPanel } from "../_components/auth-monitoring-panel";

export default function AdminAuthMonitoringPage(): React.ReactElement {
  const t = useTranslations("admin.monitoring");
  return (
    <div className="space-y-4">
      <header>
        <h2 className="text-lg font-medium">{t("auth_title")}</h2>
        <p className="text-sm text-muted-foreground">
          {t("auth_subtitle_prefix")}{" "}
          <code className="mx-1 rounded bg-muted px-1 py-0.5 text-xs">
            auth_trace_id
          </code>{" "}
          {t("auth_subtitle_suffix")}
        </p>
      </header>
      <AuthMonitoringPanel />
    </div>
  );
}
