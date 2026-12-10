import { cn } from "cn";

import { Badge } from "@/components/ui/badge";
import type { Locale } from "@/i18n";
import laneCopy from "@/messages/lanes/wave4.json";

export type ScoreBand = "high" | "medium" | "low" | "new";

const BAND_CLASS: Record<ScoreBand, string> = {
  high: "bg-green-100 text-green-800",
  medium: "bg-amber-100 text-amber-800",
  low: "bg-gray-100 text-gray-600",
  new: "bg-blue-100 text-blue-800",
};

export function scoreBand(score: number | null | undefined): ScoreBand {
  if (score === null || score === undefined || !Number.isFinite(score)) {
    return "new";
  }
  if (score >= 80) {
    return "high";
  }
  if (score >= 60) {
    return "medium";
  }
  return "low";
}

/**
 * Compact score pill for job lists. Colour encodes the band (green / amber /
 * grey) and an unscored posting reads as "New" instead of a dash.
 */
export function ScoreBadge({
  score,
  locale,
  className,
}: {
  score: number | null | undefined;
  locale: Locale;
  className?: string;
}) {
  const band = scoreBand(score);
  const text =
    band === "new"
      ? laneCopy[locale]["jobs.badge.new"]
      : `${Math.round(score as number)}%`;
  return (
    <Badge
      data-slot="score-badge"
      data-band={band}
      className={cn(BAND_CLASS[band], className)}
    >
      {text}
    </Badge>
  );
}
