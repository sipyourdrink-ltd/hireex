"use client";

/* MT-963 — role-archetype catalogue chip strip.
 *
 * Renders one chip per catalogue entry (FDE / Applied AI / Backend / …).
 * Click cycles through three states: neutral → prefer (★) → avoid (✕) →
 * neutral. Selection persists into ``users.role_preferences``; the
 * deterministic re-rank in ``core.scoring.per_user.apply_user_rerank``
 * lifts preferred archetypes by +15 pt and lowers avoided ones by
 * -10 pt.
 *
 * Apple-simple: tap a chip and your /score list re-ranks instantly
 * (no LLM round-trip). Power-user-friendly: the count badge + the
 * "x avoiding" line make the funnel narrative explicit.
 */

import { useTranslations } from "next-intl";

import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

export interface RolePreferenceChipsProps {
  /** Catalogue slugs the operator currently exposes. */
  catalogue: { slug: string; label: string }[];
  /** Current selection — slugs in ``prefer`` get the ★ chip; ``avoid`` ✕. */
  prefer: string[];
  avoid: string[];
  /** Notify parent of a new triple-state. */
  onChange: (next: { prefer: string[]; avoid: string[] }) => void;
  disabled?: boolean;
}

type ChipState = "neutral" | "prefer" | "avoid";

const CYCLE: Record<ChipState, ChipState> = {
  neutral: "prefer",
  prefer: "avoid",
  avoid: "neutral",
};

export function RolePreferenceChips({
  catalogue,
  prefer,
  avoid,
  onChange,
  disabled = false,
}: RolePreferenceChipsProps) {
  const t = useTranslations("app.preferences.role");

  const stateOf = (slug: string): ChipState =>
    prefer.includes(slug) ? "prefer" : avoid.includes(slug) ? "avoid" : "neutral";

  const cycle = (slug: string) => {
    const next = CYCLE[stateOf(slug)];
    const newPrefer = prefer.filter((s) => s !== slug);
    const newAvoid = avoid.filter((s) => s !== slug);
    if (next === "prefer") newPrefer.push(slug);
    if (next === "avoid") newAvoid.push(slug);
    onChange({ prefer: newPrefer, avoid: newAvoid });
  };

  return (
    <div className="grid gap-3 rounded-md border border-border bg-card p-4">
      <div className="flex items-baseline justify-between gap-3">
        <div className="grid gap-0.5">
          <span className="text-sm font-medium text-foreground">
            {t("label")}
          </span>
          <span className="text-xs text-muted-foreground">{t("hint")}</span>
        </div>
        <span className="text-xs text-muted-foreground">
          {t("summary", {
            preferred: prefer.length,
            avoided: avoid.length,
          })}
        </span>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {catalogue.map((entry) => {
          const s = stateOf(entry.slug);
          return (
            <button
              key={entry.slug}
              type="button"
              onClick={() => cycle(entry.slug)}
              disabled={disabled}
              aria-pressed={s !== "neutral"}
              className={cn(
                "inline-flex items-center gap-1 rounded-full border px-3 py-1 text-xs transition-colors",
                "disabled:cursor-not-allowed disabled:opacity-50",
                s === "neutral" &&
                  "border-border bg-background text-foreground hover:bg-muted",
                s === "prefer" &&
                  "border-primary bg-primary text-primary-foreground hover:bg-primary/85",
                s === "avoid" &&
                  "border-destructive/40 bg-destructive/10 text-destructive line-through",
              )}
            >
              {s === "prefer" ? "★ " : s === "avoid" ? "✕ " : ""}
              {entry.label}
            </button>
          );
        })}
      </div>
      {catalogue.length === 0 && (
        <Badge variant="outline">{t("catalogue_empty")}</Badge>
      )}
    </div>
  );
}
