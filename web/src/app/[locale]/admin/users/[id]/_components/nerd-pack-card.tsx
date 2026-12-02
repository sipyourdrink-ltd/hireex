/* MT-979 — admin "Nerd Pack" grant/revoke card.
 *
 * One toggle button + an optional `<input type="date">` for the
 * "until" cutoff. The card mirrors the shape of the since-removed
 * send-login-link card
 * (MT-970) so the per-user admin page stays visually coherent.
 *
 * Strings come from `admin.users.nerd_pack.*`. Toast copy splits on
 * the action (grant vs revoke) so the operator gets unambiguous
 * feedback — the previous "action complete" copy made it impossible
 * to tell at a glance whether the click toggled ON or OFF.
 */
"use client";

import { useTranslations } from "next-intl";
import { useMemo, useState } from "react";
import { toast } from "sonner";

import { useToggleNerdPack } from "@/lib/admin";

const _DAY_MS = 24 * 60 * 60 * 1000;
const _DEFAULT_GRANT_DAYS = 30;

/** Format an ISO timestamp as `YYYY-MM-DD` for display. */
function _formatDate(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toISOString().slice(0, 10);
}

/** Default `until` value for the date input — today + 30d, YYYY-MM-DD. */
function _defaultUntilInput(): string {
  return new Date(Date.now() + _DEFAULT_GRANT_DAYS * _DAY_MS)
    .toISOString()
    .slice(0, 10);
}

export function NerdPackCard({
  userId,
  hasNerdPack,
  nerdPackUntil,
}: {
  userId: string;
  hasNerdPack: boolean;
  nerdPackUntil: string | null;
}): React.ReactElement {
  const t = useTranslations("admin.users.nerd_pack");
  const [enabled, setEnabled] = useState<boolean>(hasNerdPack);
  const [until, setUntil] = useState<string>(nerdPackUntil ?? "");
  const [untilOverride, setUntilOverride] = useState<string>(
    () => _formatDate(nerdPackUntil) || _defaultUntilInput(),
  );
  const toggle = useToggleNerdPack(userId);

  const stateLabel = useMemo(() => {
    if (!enabled) return t("not_active");
    const dateStr = _formatDate(until);
    return dateStr
      ? t("active_until", { date: dateStr })
      : t("not_active");
  }, [enabled, until, t]);

  function handleSubmit(e: React.FormEvent<HTMLFormElement>): void {
    e.preventDefault();
    const next = !enabled;
    // ISO 8601 with UTC end-of-day so the cutoff lands at the same
    // wall-clock moment regardless of the operator's tz. Backend
    // recomputes "active" against `now()` in UTC.
    const untilIso =
      next && untilOverride
        ? new Date(`${untilOverride}T23:59:59Z`).toISOString()
        : null;
    toggle.mutate(
      next ? { enabled: true, until: untilIso } : { enabled: false },
      {
        onSuccess: (data) => {
          setEnabled(data.has_nerd_pack);
          setUntil(data.nerd_pack_until ?? "");
          if (data.has_nerd_pack) {
            toast.success(t("success_grant"));
          } else {
            toast.success(t("success_revoke"));
          }
        },
        onError: (err) => {
          toast.error(t("error", { reason: err.message }));
        },
      },
    );
  }

  return (
    <section
      aria-labelledby="nerd-pack-heading"
      className="space-y-3 rounded-md border border-border bg-card p-4"
    >
      <h3
        id="nerd-pack-heading"
        className="text-sm font-medium text-foreground"
      >
        {t("title")}
      </h3>
      <p className="text-sm text-muted-foreground">{stateLabel}</p>
      <form onSubmit={handleSubmit} className="flex flex-wrap items-center gap-2">
        {!enabled && (
          <label className="flex items-center gap-2 text-sm text-muted-foreground">
            <span>{t("until_label")}</span>
            <input
              type="date"
              value={untilOverride}
              onChange={(e) => setUntilOverride(e.target.value)}
              className="h-8 rounded-md border border-border bg-background px-2 text-sm"
            />
          </label>
        )}
        <button
          type="submit"
          disabled={toggle.isPending}
          className="h-8 rounded-md border border-border bg-primary px-3 text-sm font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
        >
          {toggle.isPending ? "…" : enabled ? t("disable") : t("enable")}
        </button>
      </form>
    </section>
  );
}
