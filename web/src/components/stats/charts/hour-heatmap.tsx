"use client";

/**
 * Hour-of-day arrivals heatmap — 7 × 24 grid, cell intensity = count.
 *
 * Decision this chart supports: "when should I run the pipeline?"
 * Cells lit up between 9am-5pm Mon-Fri = the feeds publish in
 * business hours; evening / weekend heat = something is firing outside
 * the window we're watching. Informs the ingest cron.
 *
 * Hand-rolled SVG because Recharts doesn't ship a heatmap primitive.
 * Dense (no cell gaps) so the grid reads as a single field.
 */

import { StatsChartCard } from "@/components/stats/charts/stats-chart-card";
import type { HeatmapCell, StatsWindow } from "@/lib/api";
import { cn } from "@/lib/utils";

interface HourHeatmapProps {
  data: HeatmapCell[];
  window: StatsWindow;
  onRangeChange: (window: StatsWindow) => void;
  dateRange?: string;
}

// Postgres EXTRACT(dow) returns 0 = Sunday. Label the rows accordingly.
const DOW_LABELS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

function computeAnnotation(
  data: HeatmapCell[],
): { text: string | undefined; hot: HeatmapCell | null } {
  if (data.length === 0) return { text: undefined, hot: null };
  const total = data.reduce((s, c) => s + c.count, 0);
  if (total === 0) return { text: undefined, hot: null };
  const hot = data.reduce((best, cur) =>
    cur.count > best.count ? cur : best,
  );
  const dow = DOW_LABELS[hot.dow] ?? `dow${hot.dow}`;
  const hour = `${String(hot.hour).padStart(2, "0")}:00`;
  return {
    text: `Hottest slot: ${dow} ${hour} UTC — ${hot.count} postings landed in that hour.`,
    hot,
  };
}

export function HourHeatmap({
  data,
  window,
  onRangeChange,
  dateRange,
}: HourHeatmapProps) {
  const isEmpty = data.length === 0;
  const { text: annotation, hot } = computeAnnotation(data);
  // Densify: map of `${dow}-${hour}` => count.
  const grid = new Map<string, number>();
  for (const cell of data) grid.set(`${cell.dow}-${cell.hour}`, cell.count);
  const max = data.reduce((m, c) => Math.max(m, c.count), 0);

  return (
    <StatsChartCard
      title="When are fresh roles posted?"
      subtitle="Rows fetched by day-of-week × hour UTC. Bright cells = when feeds publish; dark cells = quiet windows."
      annotation={annotation}
      dateRange={dateRange}
      window={window}
      onRangeChange={onRangeChange}
      isEmpty={isEmpty}
      empty="No ingest activity yet in this window."
      height={240}
    >
      <div
        role="img"
        aria-label={annotation ?? "Arrival heatmap"}
        className="overflow-x-auto"
      >
        <table className="w-full border-separate [border-spacing:1px]">
          <thead>
            <tr>
              <th className="w-9" />
              {Array.from({ length: 24 }, (_, h) => (
                <th
                  key={h}
                  className={cn(
                    "px-0 pb-1 font-mono text-[9px] text-muted-foreground",
                    h % 3 === 0 ? "opacity-100" : "opacity-0",
                  )}
                  scope="col"
                >
                  {String(h).padStart(2, "0")}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {DOW_LABELS.map((label, dow) => (
              <tr key={label}>
                <th
                  scope="row"
                  className="pr-2 text-right font-mono text-[10px] uppercase tracking-[0.08em] text-muted-foreground"
                >
                  {label}
                </th>
                {Array.from({ length: 24 }, (_, hour) => {
                  const key = `${dow}-${hour}`;
                  const count = grid.get(key) ?? 0;
                  const intensity = max > 0 ? count / max : 0;
                  const isHot =
                    hot != null && hot.dow === dow && hot.hour === hour;
                  return (
                    <td
                      key={key}
                      title={`${label} ${String(hour).padStart(2, "0")}:00 — ${count} rows`}
                      className={cn(
                        "h-5 rounded-[2px] border border-transparent transition-colors",
                        isHot && "ring-1 ring-foreground/50",
                      )}
                      style={{
                        backgroundColor:
                          count === 0
                            ? "var(--muted)"
                            : `color-mix(in oklch, var(--chart-1) ${Math.max(
                                10,
                                Math.round(intensity * 100),
                              )}%, transparent)`,
                      }}
                    />
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </StatsChartCard>
  );
}
