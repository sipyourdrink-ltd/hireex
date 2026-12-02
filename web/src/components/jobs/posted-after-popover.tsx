/* Posted-after popover for the jobs toolbar. Gives the user the common
 * presets (24h / 7d / 30d) plus a "custom" date via react-day-picker.
 * Writes an ISO timestamp to `filters.setPostedAfter`; the preset buttons
 * simply compute `now - N hours`, custom snaps to the local midnight of
 * the picked day. Replaces the old pill row in `jobs-toolbar.tsx`. */
"use client";

import "react-day-picker/dist/style.css";

import { CalendarIcon, ChevronDown } from "lucide-react";
import * as React from "react";

import { Calendar } from "@/components/ui/calendar";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import type { useJobsFilters } from "@/hooks/use-jobs-filters";

type JobsFilters = ReturnType<typeof useJobsFilters>;

const PRESETS: readonly { label: string; hours: number }[] = [
  { label: "Last 24h", hours: 24 },
  { label: "Last 7d", hours: 24 * 7 },
  { label: "Last 30d", hours: 24 * 30 },
] as const;

function hoursAgoISO(hours: number): string {
  return new Date(Date.now() - hours * 3600 * 1000).toISOString();
}

/** Maps an ISO string back onto the preset whose offset matches within
 *  ~1 hour so the active preset stays highlighted after a reload. */
function matchPreset(iso: string | null): number | null {
  if (!iso) return null;
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return null;
  const hours = (Date.now() - t) / (3600 * 1000);
  for (const p of PRESETS) {
    if (Math.abs(p.hours - hours) <= 1) return p.hours;
  }
  return null;
}

function formatShort(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

function triggerLabel(iso: string | null): string {
  if (!iso) return "Any time";
  const preset = matchPreset(iso);
  if (preset === 24) return "Last 24h";
  if (preset === 24 * 7) return "Last 7d";
  if (preset === 24 * 30) return "Last 30d";
  return `${formatShort(iso)}+`;
}

interface PostedAfterPopoverProps {
  filters: JobsFilters;
  /** When true, the popover footer surfaces "Clear this filter" /
   *  "Clear all filters" buttons next to a "no matching rows" line.
   *  The toolbar lifts this from the empty-state of the table query. */
  noMatches?: boolean;
}

export function PostedAfterPopover({
  filters,
  noMatches = false,
}: PostedAfterPopoverProps) {
  const activePreset = matchPreset(filters.posted_after);
  const label = triggerLabel(filters.posted_after);
  const active = filters.posted_after != null;

  const customSelected = React.useMemo<Date | undefined>(() => {
    if (!filters.posted_after || activePreset != null) return undefined;
    const d = new Date(filters.posted_after);
    return Number.isNaN(d.getTime()) ? undefined : d;
  }, [filters.posted_after, activePreset]);

  const onPickCustom = (d: Date | undefined) => {
    if (!d) return;
    // Snap to local midnight so "jobs posted on or after this date" reads
    // intuitively regardless of the user's timezone.
    const snapped = new Date(d.getFullYear(), d.getMonth(), d.getDate());
    filters.setPostedAfter(snapped.toISOString());
  };

  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label="Filter by posting date"
          className={`inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-xs font-medium hover:bg-accent ${
            active ? "text-foreground" : "text-muted-foreground"
          }`}
        >
          <CalendarIcon className="size-3" />
          {label}
          <ChevronDown className="size-3" />
        </button>
      </PopoverTrigger>
      <PopoverContent className="w-[calc(100vw-2rem)] p-0 sm:w-auto">
        <div className="flex flex-col gap-2 p-2">
          <div className="flex flex-wrap gap-1">
            <PresetButton
              label="Any"
              active={!active}
              onClick={() => filters.setPostedAfter(null)}
            />
            {PRESETS.map((p) => (
              <PresetButton
                key={p.hours}
                label={p.label}
                active={activePreset === p.hours}
                onClick={() => filters.setPostedAfter(hoursAgoISO(p.hours))}
              />
            ))}
          </div>
          <div className="border-t pt-1">
            <div className="px-1 pb-1 text-[11px] text-muted-foreground">
              Custom — posted on or after
            </div>
            <Calendar
              mode="single"
              selected={customSelected}
              onSelect={onPickCustom}
              defaultMonth={customSelected}
              disabled={{ after: new Date() }}
            />
          </div>
          {active && (
            <div className="flex justify-end border-t pt-2">
              <button
                type="button"
                onClick={() => filters.setPostedAfter(null)}
                className="rounded px-2 py-1 text-xs text-muted-foreground hover:bg-accent"
              >
                Clear
              </button>
            </div>
          )}
          {noMatches && (
            <div
              role="status"
              aria-live="polite"
              className="grid gap-1.5 border-t px-1 pb-1 pt-2 text-[11px]"
            >
              <p className="text-destructive">
                No rows in this date window.
              </p>
              <div className="flex flex-wrap gap-1">
                <button
                  type="button"
                  onClick={() => filters.setPostedAfter(null)}
                  className="rounded border px-2 py-1 text-xs font-medium text-foreground hover:bg-accent"
                >
                  Clear this filter
                </button>
                <button
                  type="button"
                  onClick={() => filters.reset()}
                  className="rounded border px-2 py-1 text-xs font-medium text-foreground hover:bg-accent"
                >
                  Clear all filters
                </button>
              </div>
            </div>
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}

function PresetButton({
  label,
  active,
  onClick,
}: {
  label: string;
  active: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={`rounded px-2 py-1 text-xs transition-colors ${
        active
          ? "bg-primary text-primary-foreground"
          : "text-muted-foreground hover:bg-accent"
      }`}
    >
      {label}
    </button>
  );
}
