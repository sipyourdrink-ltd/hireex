"use client";

/* MT-930 — per-user `min_unified_score` floor slider.
 *
 * Single horizontal Radix slider (0..100) bound to
 * ``users.min_unified_score``. Saving is debounced at the parent level —
 * this component is presentational + emits onChange. ``null`` means "no
 * floor" (default for a fresh user); a click on "Reset" clears it.
 *
 * Designed to be Apple-simple for casual users yet usable by techies:
 * the +/- pair affords keyboard tweaking, the live numeric badge shows
 * the current value, and a small contextual line explains the user-
 * facing effect ("hide jobs scored below {value}").
 */

import { useTranslations } from "next-intl";

import { Slider } from "@/components/ui/slider";
import { Button } from "@/components/ui/button";

export interface MinScoreSliderProps {
  /** Current floor; ``null`` = no floor. */
  value: number | null;
  /** Notify parent of a new value (or ``null`` when cleared). */
  onChange: (next: number | null) => void;
  /** Disable interaction (e.g. while saving / read-only context). */
  disabled?: boolean;
}

export function MinScoreSlider({
  value,
  onChange,
  disabled = false,
}: MinScoreSliderProps) {
  const t = useTranslations("app.preferences.min_score");

  const effective = value ?? 0;
  const isOff = value === null;

  return (
    <div className="grid gap-3 rounded-md border border-border bg-card p-4">
      <div className="flex items-center justify-between gap-3">
        <div className="grid gap-0.5">
          <span className="text-sm font-medium text-foreground">
            {t("label")}
          </span>
          <span className="text-xs text-muted-foreground">
            {isOff
              ? t("hint_off")
              : t("hint_on", { value: effective.toString() })}
          </span>
        </div>
        <div className="flex items-center gap-2">
          <span
            aria-live="polite"
            className="inline-flex h-8 min-w-[48px] items-center justify-center rounded-md border border-border bg-muted px-2 text-sm font-mono tabular-nums"
          >
            {isOff ? t("badge_off") : effective}
          </span>
          {!isOff && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => onChange(null)}
              disabled={disabled}
              aria-label={t("reset_aria")}
            >
              {t("reset")}
            </Button>
          )}
        </div>
      </div>
      <Slider
        value={[effective]}
        min={0}
        max={100}
        step={5}
        disabled={disabled}
        onValueChange={(values) => {
          const next = values[0] ?? 0;
          onChange(next === 0 ? null : next);
        }}
        aria-label={t("label")}
      />
    </div>
  );
}
