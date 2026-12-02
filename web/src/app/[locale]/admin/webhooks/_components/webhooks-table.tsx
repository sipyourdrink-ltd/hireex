/* Webhooks inbox + drift queue. Status filter is a tiny dropdown above
 * the table; retry button POSTs to /admin/webhooks/{id}/retry. */
"use client";

import { useTranslations } from "next-intl";
import { useState } from "react";

import { InfoChip } from "@/components/admin/InfoChip";
import { useAdminWebhooks, useWebhookRetry } from "@/lib/admin";

export function WebhooksTable(): React.ReactElement {
  const t = useTranslations("admin.webhooks");
  const tErr = useTranslations("admin.errors");
  const [filter, setFilter] = useState<string>("");
  const { data, isLoading, isError } = useAdminWebhooks(filter || undefined);
  const retry = useWebhookRetry();

  if (isLoading) return <p className="text-sm text-muted-foreground">…</p>;
  if (isError || !data) {
    return <p className="text-sm text-destructive">{tErr("load_failed")}</p>;
  }
  return (
    <section className="space-y-3">
      <header className="flex items-baseline justify-between">
        <h2 className="text-lg font-medium">
          {t("title")}
          <InfoChip id="webhooks.signing_secret" />
          <InfoChip id="webhooks.last_event_id" />
        </h2>
        <select
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          className="h-8 rounded-md border border-border bg-background px-2 text-sm"
        >
          <option value="">{t("filter_status_any")}</option>
          <option value="processed">{t("filter_status_processed")}</option>
          <option value="unprocessed">
            {t("filter_status_unprocessed")}
          </option>
          <option value="error">{t("filter_status_error")}</option>
        </select>
      </header>
      <div className="overflow-x-auto rounded-md border border-border">
        <table className="w-full text-sm">
          <thead className="bg-muted/40 text-left text-xs uppercase text-muted-foreground">
            <tr>
              <th className="px-3 py-2">{t("column_provider")}</th>
              <th className="px-3 py-2">{t("column_event_type")}</th>
              <th className="px-3 py-2">{t("column_received_at")}</th>
              <th className="px-3 py-2">{t("column_processed_at")}</th>
              <th className="px-3 py-2 text-right">{t("column_attempts")}</th>
              <th className="px-3 py-2">{t("column_last_error")}</th>
              <th className="px-3 py-2"></th>
            </tr>
          </thead>
          <tbody>
            {data.events.map((row) => (
              <tr key={row.id} className="border-t border-border">
                <td className="px-3 py-2 font-mono text-xs">{row.provider}</td>
                <td className="px-3 py-2 font-mono text-xs">
                  {row.event_type ?? "—"}
                </td>
                <td className="px-3 py-2 text-xs text-muted-foreground">
                  {row.received_at?.slice(0, 16).replace("T", " ")}
                </td>
                <td className="px-3 py-2 text-xs text-muted-foreground">
                  {row.processed_at?.slice(0, 16).replace("T", " ") ?? "—"}
                </td>
                <td className="px-3 py-2 text-right tabular-nums">
                  {row.attempts}
                </td>
                <td className="px-3 py-2 text-xs text-destructive">
                  {row.last_error ? row.last_error.slice(0, 60) : "—"}
                </td>
                <td className="px-3 py-2 text-right">
                  <button
                    type="button"
                    onClick={() => retry.mutate(row.id)}
                    className="rounded border border-border px-2 py-0.5 text-xs hover:bg-accent"
                  >
                    {t("action_retry")}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
