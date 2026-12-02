/* /admin/monitoring — 5 live diagnostic surfaces (MT-45). */
"use client";

import { useTranslations } from "next-intl";

import { MonitoringPanels } from "./_components/monitoring-panels";

export default function AdminMonitoringPage(): React.ReactElement {
  const t = useTranslations("admin.monitoring");
  return (
    <div className="space-y-4">
      <header>
        <h2 className="text-lg font-medium">{t("title")}</h2>
        <p className="text-sm text-muted-foreground">{t("subtitle")}</p>
      </header>
      <MonitoringPanels />
    </div>
  );
}
