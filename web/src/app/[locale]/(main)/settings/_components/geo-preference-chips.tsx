"use client";

/* MT-932 — geo bucket chip strip + home-country input.
 *
 * One row of four toggle chips (remote-abroad / remote-local /
 * hybrid-local / onsite-local) plus a small country input. Selection
 * persists into ``users.geo_preferences`` and drives the deterministic
 * filter in ``core.scoring.per_user.matches_geo_buckets``. Apple-simple
 * default = all chips on (no filter); empty selection (every chip off)
 * is meaningful and renders an inline "pick at least one" nudge so
 * power users can revert obvious mistakes.
 */

import { useTranslations } from "next-intl";

import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

export interface GeoPreferenceChipsProps {
  /** Closed enum slugs from the catalogue endpoint. */
  buckets: string[];
  /** Currently selected bucket slugs. */
  selected: string[];
  /** Optional home-country label (e.g. "Israel"). */
  country: string | null;
  onChange: (next: { buckets: string[]; country: string | null }) => void;
  disabled?: boolean;
}

export function GeoPreferenceChips({
  buckets,
  selected,
  country,
  onChange,
  disabled = false,
}: GeoPreferenceChipsProps) {
  const t = useTranslations("app.preferences.geo");

  const toggle = (slug: string) => {
    const next = selected.includes(slug)
      ? selected.filter((s) => s !== slug)
      : [...selected, slug];
    onChange({ buckets: next, country });
  };

  const empty = selected.length === 0;

  return (
    <div className="grid gap-3 rounded-md border border-border bg-card p-4">
      <div className="grid gap-0.5">
        <span className="text-sm font-medium text-foreground">
          {t("label")}
        </span>
        <span className="text-xs text-muted-foreground">{t("hint")}</span>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {buckets.map((slug) => {
          const isOn = selected.includes(slug);
          return (
            <button
              key={slug}
              type="button"
              onClick={() => toggle(slug)}
              disabled={disabled}
              aria-pressed={isOn}
              className={cn(
                "inline-flex items-center gap-1 rounded-full border px-3 py-1 text-xs transition-colors",
                "disabled:cursor-not-allowed disabled:opacity-50",
                isOn
                  ? "border-primary bg-primary text-primary-foreground hover:bg-primary/85"
                  : "border-border bg-background text-foreground hover:bg-muted",
              )}
            >
              {/* Try the localized bucket label; fall back to the slug if the
                  message bundle is missing the key (e.g. a custom bucket the
                  operator added before the i18n catch-up). */}
              {t.has(`bucket.${slug}`)
                ? t(`bucket.${slug}` as string)
                : slug.replace(/_/g, " ")}
            </button>
          );
        })}
      </div>
      {empty && (
        <p className="text-xs text-amber-700 dark:text-amber-400">
          {t("nudge_empty")}
        </p>
      )}
      <label className="grid gap-1">
        <span className="text-xs text-muted-foreground">
          {t("country_label")}
        </span>
        <Input
          value={country ?? ""}
          onChange={(e) => {
            const trimmed = e.target.value;
            onChange({
              buckets: selected,
              country: trimmed.trim() ? trimmed : null,
            });
          }}
          placeholder={t("country_placeholder")}
          disabled={disabled}
          maxLength={80}
        />
      </label>
    </div>
  );
}
