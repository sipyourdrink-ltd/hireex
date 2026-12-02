"use client";

/* Batch W (MT-930 / MT-932 / MT-963) — "Filtered by your preferences" strip.
 *
 * Renders a compact summary of the user's persisted score knobs above
 * the /score list. Three chip clusters:
 *   1. ``min_unified_score`` floor.
 *   2. Geo bucket selection (count + first slug).
 *   3. Role-archetype boost / penalty count.
 *
 * The strip is hidden when no preference is set (the user is in the
 * default "show me everything" posture). A single "Edit" link points
 * at /settings/preferences so power users can iterate without leaving
 * the score surface for long.
 */

import Link from "next/link";
import { useTranslations } from "next-intl";

import { Badge } from "@/components/ui/badge";
import type { UserPreferences } from "@/lib/api";

export interface ActiveFiltersStripProps {
  preferences: UserPreferences | null | undefined;
}

export function ActiveFiltersStrip({ preferences }: ActiveFiltersStripProps) {
  const t = useTranslations("app.preferences.strip");

  if (!preferences) return null;
  const { min_unified_score, role_preferences, geo_preferences } = preferences;
  const hasFloor =
    typeof min_unified_score === "number" && min_unified_score > 0;
  const hasRole =
    !!role_preferences &&
    (role_preferences.prefer.length > 0 || role_preferences.avoid.length > 0);
  const hasGeo =
    !!geo_preferences && geo_preferences.buckets.length > 0;

  if (!hasFloor && !hasRole && !hasGeo) return null;

  return (
    <div
      className="flex flex-wrap items-center gap-2 rounded-md border border-border bg-muted/40 px-3 py-2 text-xs"
      data-testid="active-filters-strip"
    >
      <span className="font-medium text-foreground">{t("title")}</span>
      {hasFloor && (
        <Badge variant="secondary">
          {t("floor", { value: min_unified_score!.toString() })}
        </Badge>
      )}
      {hasGeo && (
        <Badge variant="secondary">
          {t("geo", { count: geo_preferences!.buckets.length })}
        </Badge>
      )}
      {hasRole && (
        <Badge variant="secondary">
          {t("role", {
            preferred: role_preferences!.prefer.length,
            avoided: role_preferences!.avoid.length,
          })}
        </Badge>
      )}
      <Link
        href="/settings/preferences"
        className="ml-auto text-muted-foreground underline-offset-2 hover:text-foreground hover:underline"
      >
        {t("edit_link")}
      </Link>
    </div>
  );
}
