/* Admin settings panel: mode-toggle (single switch with confirm) +
 * ultra-admin allowlist (read-only) + "send myself a magic link"
 * audit button. The toggle confirm step is one-time per click and
 * mandatory for the mode flip — the API records the audit row. */
"use client";

import { useTranslations } from "next-intl";

import { InfoChip } from "@/components/admin/InfoChip";
import {
  useAdminSettings,
  useFlipMode,
  useSelfMagicLink,
} from "@/lib/admin";

export function SettingsPanel(): React.ReactElement {
  const t = useTranslations("admin.settings");
  const tErr = useTranslations("admin.errors");
  const { data, isLoading, isError } = useAdminSettings();
  const flip = useFlipMode();
  const self = useSelfMagicLink();

  if (isLoading) return <p className="text-sm text-muted-foreground">…</p>;
  if (isError || !data) {
    return <p className="text-sm text-destructive">{tErr("load_failed")}</p>;
  }
  const isLive = data.mode === "live";

  return (
    <section className="max-w-xl space-y-6">
      <header>
        <h2 className="text-lg font-medium">{t("title")}</h2>
      </header>

      <div className="rounded-md border border-border p-4">
        <div className="flex items-center justify-between">
          <div>
            <div className="text-sm font-medium">
              {t("mode_label")}
              <InfoChip id="settings.feature_flag" />
            </div>
            <div className="mt-1 text-xs text-muted-foreground">
              {isLive ? t("mode_live") : t("mode_preflight")}
            </div>
          </div>
          <button
            type="button"
            onClick={() => {
              const next = isLive ? "preflight" : "live";
              if (next === "live" && !window.confirm(t("mode_confirm_flip"))) {
                return;
              }
              flip.mutate(next);
            }}
            disabled={flip.isPending}
            className="rounded border border-border px-3 py-1.5 text-sm hover:bg-accent disabled:opacity-50"
          >
            {isLive ? t("mode_preflight") : t("mode_live")}
          </button>
        </div>
      </div>

      <div className="rounded-md border border-border p-4">
        <div className="text-sm font-medium">{t("ultra_admins_label")}</div>
        <p className="mt-1 text-xs text-muted-foreground">
          {t("ultra_admins_help")}
        </p>
        <ul className="mt-2 space-y-1 font-mono text-xs">
          {data.ultra_admins.map((email) => (
            <li key={email}>{email}</li>
          ))}
        </ul>
      </div>

      <div className="rounded-md border border-border p-4">
        <button
          type="button"
          onClick={() => self.mutate()}
          disabled={self.isPending}
          className="rounded border border-border px-3 py-1.5 text-sm hover:bg-accent disabled:opacity-50"
        >
          {t("self_link_button")}
        </button>
        {self.isSuccess ? (
          <p className="mt-2 text-xs text-muted-foreground">
            {t("self_link_sent")}
          </p>
        ) : null}
      </div>
    </section>
  );
}
