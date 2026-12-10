"use client";

import { useEffect, useRef } from "react";
import type { Locale } from "@/i18n";
import { jobsCopy } from "@/lib/job-controls-copy";
import wave4 from "@/messages/lanes/wave4.json";
import { cn } from "cn";

/** Score bands shared by the ring, the drawer header and the axis bars. */
export type TierKey = "applied" | "next" | "maybe" | "skip";

const TIERS: Record<
  TierKey,
  { min: number; label: "great" | "next" | "maybe" | "skip"; color: string; labelClass: string }
> = {
  applied: {
    min: 85,
    label: "great",
    color: "var(--state-success-foreground)",
    labelClass: "text-[color:var(--state-success-foreground)]",
  },
  next: {
    min: 70,
    label: "next",
    color: "var(--primary)",
    labelClass: "text-primary",
  },
  maybe: {
    min: 50,
    label: "maybe",
    color: "var(--chart-3)",
    labelClass: "text-[color:var(--chart-3)]",
  },
  skip: {
    min: 0,
    label: "skip",
    color: "var(--muted-foreground)",
    labelClass: "text-muted-foreground",
  },
};

export function tierForScore(score: number): TierKey {
  if (score >= TIERS.applied.min) return "applied";
  if (score >= TIERS.next.min) return "next";
  if (score >= TIERS.maybe.min) return "maybe";
  return "skip";
}

export function tierLabel(score: number, locale: Locale): string {
  return jobsCopy(locale)[TIERS[tierForScore(score)].label];
}

export function tierColor(tier: TierKey): string {
  return TIERS[tier].color;
}

export interface TierRingProps {
  locale: Locale;
  score: number;
  size?: number;
  stroke?: number;
  hideLabel?: boolean;
  className?: string;
}

/**
 * Conic-gradient donut with the score in the centre and the tier eyebrow
 * below. The fill colour follows the same bands as the axis bars. The arc
 * sweeps from 0 to the score once on mount (600ms ease-out); with
 * prefers-reduced-motion it renders at the final value immediately. The sweep
 * drives a CSS custom property directly, never React state.
 */
export function TierRing({
  locale,
  score,
  size = 56,
  stroke = 3,
  hideLabel = false,
  className,
}: TierRingProps) {
  const arcRef = useRef<HTMLDivElement>(null);
  const safeSize = Math.max(28, Math.min(160, Math.round(size)));
  const safeStroke = Math.max(1, Math.min(Math.floor(safeSize / 4), Math.round(stroke)));
  const clamped = Math.max(0, Math.min(100, Math.round(score)));
  const tier = tierForScore(clamped);
  const label = tierLabel(clamped, locale);
  const { color, labelClass } = TIERS[tier];
  const deg = (clamped / 100) * 360;

  // The arc paints through the ref style only on mount; score changes
  // are rendered directly by the style prop below.
  useEffect(() => {
    const el = arcRef.current;
    if (!el) return;
    el.style.background = `conic-gradient(${color} 0 0deg, var(--border) 0deg 360deg)`;
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduced || deg === 0) {
      el.style.background = `conic-gradient(${color} 0 ${deg}deg, var(--border) ${deg}deg 360deg)`;
      return;
    }
    let raf = 0;
    let start: number | null = null;
    const duration = 600;
    const easeOut = (t: number) => 1 - (1 - t) * (1 - t) * (1 - t);
    const step = (now: number) => {
      if (start === null) start = now;
      const progress = Math.min(1, (now - start) / duration);
      const current = (deg * easeOut(progress)).toFixed(2);
      el.style.background = `conic-gradient(${color} 0 ${current}deg, var(--border) ${current}deg 360deg)`;
      if (progress < 1) {
        raf = requestAnimationFrame(step);
      }
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [color, deg]);

  return (
    <div
      className={cn("inline-flex shrink-0 flex-col items-center gap-1 text-center leading-tight", className)}
      data-tier={tier}
    >
      <div
        role="img"
        aria-label={locale === "en"
          ? `Score ${clamped} out of 100, tier ${label}`
          : `${wave4[locale]["triage.scoreAria"].replace("{score}", String(clamped))}, ${label}`}
        className="relative grid place-items-center rounded-full tier-ring-arc"
        style={{
          width: safeSize,
          height: safeSize,
          background: `conic-gradient(${color} 0 ${deg}deg, var(--border) ${deg}deg 360deg)`,
        }}
        ref={arcRef}
      >
        <div
          className="grid place-items-center rounded-full bg-card"
          style={{ width: safeSize - safeStroke * 2, height: safeSize - safeStroke * 2 }}
        >
          <span
            className="font-mono font-semibold tabular-nums text-foreground"
            style={{ fontSize: safeSize * 0.36 }}
          >
            {clamped}
          </span>
        </div>
      </div>
      {!hideLabel ? (
        <span
          className={cn(
            "text-[0.65rem] font-medium uppercase tracking-[0.14em]",
            labelClass,
          )}
        >
          {label}
        </span>
      ) : null}
    </div>
  );
}
