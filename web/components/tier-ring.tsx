import { cn } from "@/lib/utils";

/*
 * Tier palette mirrors the demo's tier-ring: the arc colour is a chart token
 * (all five are validated at 3:1 against card/background in both themes), the
 * label below reuses the same token so the ring and the eyebrow agree.
 */
const TIERS = {
  applied: { min: 85, label: "Great fit", token: "--chart-2" },
  next: { min: 70, label: "Worth a look", token: "--chart-3" },
  maybe: { min: 50, label: "Maybe", token: "--chart-1" },
  skip: { min: 0, label: "Skip", token: "--chart-5" },
} as const;

export type TierKey = keyof typeof TIERS;

export function tierForScore(score: number): TierKey {
  if (score >= TIERS.applied.min) return "applied";
  if (score >= TIERS.next.min) return "next";
  if (score >= TIERS.maybe.min) return "maybe";
  return "skip";
}

export interface TierRingProps {
  score: number;
  size?: number;
  stroke?: number;
  hideLabel?: boolean;
  className?: string;
}

/**
 * Conic-gradient donut with the score in the centre and the tier name below.
 * The number is rendered at the ring's centre; callers that need a compact
 * glyph (table rows, list rows) pass `hideLabel`.
 */
export function TierRing({
  score,
  size = 56,
  stroke = 3,
  hideLabel = false,
  className,
}: TierRingProps) {
  const safeSize = Math.max(28, Math.min(160, Math.round(size)));
  const safeStroke = Math.max(1, Math.min(Math.floor(safeSize / 4), Math.round(stroke)));
  const clamped = Math.max(0, Math.min(100, Math.round(score)));
  const tier = tierForScore(clamped);
  const { label, token } = TIERS[tier];
  const deg = (clamped / 100) * 360;

  return (
    <div
      className={cn("inline-flex flex-col items-center gap-1 leading-none", className)}
      data-tier={tier}
    >
      <div
        role="img"
        aria-label={`Fit score ${clamped} of 100, ${label}`}
        className="relative grid place-items-center rounded-full"
        style={{
          width: safeSize,
          height: safeSize,
          background: `conic-gradient(var(${token}) 0 ${deg}deg, var(--border) ${deg}deg 360deg)`,
        }}
      >
        <div
          className="grid place-items-center rounded-full bg-card"
          style={{ width: safeSize - safeStroke * 2, height: safeSize - safeStroke * 2 }}
        >
          <span
            className="font-semibold tabular-nums text-foreground"
            style={{ fontSize: Math.max(10, safeSize * 0.32) }}
          >
            {clamped}
          </span>
        </div>
      </div>
      {!hideLabel ? (
        <span className="text-[11px] font-medium tracking-wide text-muted-foreground">
          {label}
        </span>
      ) : null}
    </div>
  );
}
