"use client";

import * as React from "react";

import { Card, CardContent, CardTitle } from "@/components/ui/card";
import type { JobDayCount } from "@/lib/api";
import { cn } from "@/lib/utils";

interface RecencySparklineProps {
  data: JobDayCount[];
  /** Target window. Missing days are filled with zeros. */
  days?: number;
  className?: string;
}

/**
 * Jobs-added-per-day sparkline for the last ``days`` days.
 *
 * Hand-rolled SVG so we do not drag in recharts just for this widget.
 * Missing days are backfilled with zero counts so the curve stays
 * calibrated to real time (a three-day gap visually reads as a dip,
 * not a phantom x-axis compression).
 */
export function RecencySparkline({
  data,
  days = 14,
  className,
}: RecencySparklineProps) {
  const series = fillDays(data, days);
  const total = series.reduce((s, p) => s + p.count, 0);
  const counts = series.map((p) => p.count);
  const max = Math.max(...counts, 1);

  const width = 260;
  const height = 56;
  const step = series.length > 1 ? width / (series.length - 1) : width;
  const points = counts
    .map((v, i) => {
      const x = i * step;
      const y = height - (v / max) * height;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
  const area = `0,${height} ${points} ${width},${height}`;
  const last = counts[counts.length - 1] ?? 0;
  const first = counts[0] ?? 0;
  const trendUp = last >= first;
  // Neutral chart tokens again — the sparkline is an aggregation, not a
  // state signal. Up-trend uses a slightly brighter neutral; down-trend
  // uses a deeper one. Screen-reader users get the total / today counters
  // above the SVG, so hue carries no information here.
  const stroke = trendUp ? "var(--chart-1)" : "var(--chart-3)";
  const fill = trendUp
    ? "color-mix(in hsl, var(--chart-1) 18%, transparent)"
    : "color-mix(in hsl, var(--chart-3) 18%, transparent)";

  return (
    <Card className={cn("py-4 gap-2", className)}>
      <CardContent className="space-y-2">
        <div className="flex items-baseline justify-between">
          <CardTitle className="text-sm">New jobs (last {days}d)</CardTitle>
          <div className="text-xs tabular-nums text-muted-foreground">
            {total} total · {last} today
          </div>
        </div>
        <svg
          width="100%"
          height={height}
          viewBox={`0 0 ${width} ${height}`}
          preserveAspectRatio="none"
          aria-hidden
          className="block"
        >
          <polygon points={area} fill={fill} />
          <polyline
            fill="none"
            stroke={stroke}
            strokeWidth={1.5}
            strokeLinecap="round"
            strokeLinejoin="round"
            points={points}
          />
        </svg>
      </CardContent>
    </Card>
  );
}

/** Backfill missing days with zero counts so the sparkline is time-aligned. */
function fillDays(data: JobDayCount[], days: number): JobDayCount[] {
  const map = new Map(data.map((d) => [d.date, d.count]));
  const out: JobDayCount[] = [];
  const today = new Date();
  today.setUTCHours(0, 0, 0, 0);
  for (let i = days - 1; i >= 0; i--) {
    const d = new Date(today);
    d.setUTCDate(today.getUTCDate() - i);
    const iso = d.toISOString().slice(0, 10);
    out.push({ date: iso, count: map.get(iso) ?? 0 });
  }
  return out;
}
