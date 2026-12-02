"use client";

/**
 * TierRing — HireEx score cell.
 *
 * Replaces the flat "89" number with:
 *   • a circular conic-gradient ring (0–100 → 0–360°)
 *   • ink/muted foreground for the big number
 *   • a tier eyebrow below: top tier / next / maybe / skip — in the
 *     active locale (MT-172 routes labels through `next-intl`)
 *
 * Tier thresholds match prompts/score_job.md hard-caps:
 *   85–100  applied  (olive)
 *   70–84   next     (terracotta)
 *   50–69   maybe    (mustard)
 *    0–49   skip     (muted ink)
 *
 * Colors pull from --tier-applied/next/maybe/skip CSS vars set by the
 * Oat Milk preset, so dark mode and future themes work without edits.
 */

import { useTranslations } from "next-intl";

import { cn } from "@/lib/utils";

export type TierKey = "applied" | "next" | "maybe" | "skip";

/**
 * Reference sizes (px) for the ring. Callers should pass one of these
 * through the `size` prop so mobile / desktop stay consistent:
 *   • xs (40)  — mobile card lists, compact table rows
 *   • sm (56)  — default dashboard cell
 *   • md (72)  — secondary panels
 *   • lg (104) — drawer hero
 */
export const TIER_RING_SIZES = {
  xs: 40,
  sm: 56,
  md: 72,
  lg: 104,
} as const;

export interface TierRingProps {
  /** 0–100 */
  score: number;
  /** px — default 56 (dashboard cell); use 40 on mobile card lists */
  size?: number;
  /** px stroke — default 3 */
  stroke?: number;
  /** hide the tier label under the number */
  hideLabel?: boolean;
  className?: string;
}

const TIERS: Record<TierKey, { min: number; varName: string }> = {
  applied: { min: 85, varName: "--tier-applied" },
  next:    { min: 70, varName: "--tier-next"    },
  maybe:   { min: 50, varName: "--tier-maybe"   },
  skip:    { min:  0, varName: "--tier-skip"    },
};

export function tierForScore(score: number): TierKey {
  if (score >= TIERS.applied.min) return "applied";
  if (score >= TIERS.next.min)    return "next";
  if (score >= TIERS.maybe.min)   return "maybe";
  return "skip";
}

export function TierRing({
  score,
  size = 56,
  stroke = 3,
  hideLabel = false,
  className,
}: TierRingProps) {
  const t = useTranslations("app.tier_badge");
  // Guard against degenerate sizes so the inner bg-card disc never
  // inverts (size - stroke*2 must be > 0). Clamp to a sane range so
  // mobile callers passing 40 and drawer callers passing 104 both work.
  const safeSize = Math.max(28, Math.min(160, Math.round(size)));
  const safeStroke = Math.max(1, Math.min(Math.floor(safeSize / 4), Math.round(stroke)));
  const clamped = Math.max(0, Math.min(100, Math.round(score)));
  const tier = tierForScore(clamped);
  const { varName } = TIERS[tier];
  const label = t(tier);
  // ICU template: "Score {score} out of 100, tier {label}".
  const ariaLabel = t("aria_label", { score: clamped, label });
  const deg = (clamped / 100) * 360;
  const color = `var(${varName})`;

  return (
    <div
      className={cn("inline-flex flex-col items-center gap-1 leading-none", className)}
      data-tier={tier}
    >
      <div
        role="img"
        aria-label={ariaLabel}
        className="relative grid place-items-center rounded-full"
        style={{
          width: safeSize,
          height: safeSize,
          background: `conic-gradient(${color} 0 ${deg}deg, var(--border) ${deg}deg 360deg)`,
        }}
      >
        <div
          className="grid place-items-center rounded-full bg-card"
          style={{ width: safeSize - safeStroke * 2, height: safeSize - safeStroke * 2 }}
        >
          <span
            className="font-mono font-medium tabular-nums text-foreground"
            style={{ fontSize: safeSize * 0.36 }}
          >
            {clamped}
          </span>
        </div>
      </div>
      {!hideLabel && (
        <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-muted-foreground">
          {label}
        </span>
      )}
    </div>
  );
}
