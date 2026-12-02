/* Score range popover for the jobs toolbar. Renders a dual-thumb slider
 * over [0, 100] and commits values via `setScoreRange`, debounced so
 * dragging doesn't storm the URL / API. Replaces the pair of number
 * inputs previously used in `jobs-toolbar.tsx`. */
"use client";

import { ChevronDown } from "lucide-react";
import * as React from "react";

import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { Slider } from "@/components/ui/slider";
import type { useJobsFilters } from "@/hooks/use-jobs-filters";

type JobsFilters = ReturnType<typeof useJobsFilters>;

const MIN = 0;
const MAX = 100;
const DEBOUNCE_MS = 200;

/** localStorage key that mirrors the score range default across reloads.
 *  The URL stays the source of truth — this is only consulted on mount
 *  when the URL has no min/max. Any commit through the slider also
 *  writes back here so the next mount picks up the freshest value. */
const SCORE_RANGE_STORAGE_KEY = "hireex:triage:score-range";

interface StoredScoreRange {
  min: number | null;
  max: number | null;
}

/** Lazy reader for the persisted range. Returns ``null`` when the slot is
 *  missing, malformed, or out-of-range so the caller can fall back to the
 *  hard-coded ``MIN``/``MAX`` defaults. SSR-safe — bails when ``window``
 *  is undefined so the lazy ``useState`` initialiser stays render-safe
 *  during hydration. */
function readPersistedRange(): StoredScoreRange | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(SCORE_RANGE_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<StoredScoreRange>;
    const min =
      typeof parsed.min === "number" && parsed.min >= MIN && parsed.min <= MAX
        ? parsed.min
        : null;
    const max =
      typeof parsed.max === "number" && parsed.max >= MIN && parsed.max <= MAX
        ? parsed.max
        : null;
    if (min == null && max == null) return null;
    return { min, max };
  } catch {
    return null;
  }
}

/** Persist the current draft. Stores ``null`` for the no-filter ends so a
 *  subsequent read can distinguish "user picked the full range" from
 *  "user pinned a window". Failures are swallowed — quota errors here
 *  would only cost the persisted default, which is recoverable. */
function writePersistedRange(min: number | null, max: number | null): void {
  if (typeof window === "undefined") return;
  try {
    if (min == null && max == null) {
      window.localStorage.removeItem(SCORE_RANGE_STORAGE_KEY);
      return;
    }
    window.localStorage.setItem(
      SCORE_RANGE_STORAGE_KEY,
      JSON.stringify({ min, max }),
    );
  } catch {
    /* noop */
  }
}

interface ScoreRangePopoverProps {
  filters: JobsFilters;
  /** When true, the popover footer shows an explicit "this filter
   *  hides every row" empty-state with two escape hatches: clearing
   *  this single filter or clearing every active filter. The toolbar
   *  flips this on once the underlying ``listJobs`` query settles
   *  with zero rows. */
  noMatches?: boolean;
}

export function ScoreRangePopover({
  filters,
  noMatches = false,
}: ScoreRangePopoverProps) {
  // Local draft so the slider is snappy; we push to the URL (via the hook)
  // only after DEBOUNCE_MS of idleness.
  const [draft, setDraft] = React.useState<[number, number]>(() => {
    if (filters.min_score != null || filters.max_score != null) {
      return [filters.min_score ?? MIN, filters.max_score ?? MAX];
    }
    // No URL value → restore the persisted default if any. The
    // useEffect below mirrors the restored range into the URL so
    // downstream queries see the same window the slider does.
    const persisted = readPersistedRange();
    if (!persisted) return [MIN, MAX];
    return [persisted.min ?? MIN, persisted.max ?? MAX];
  });

  // Rehydrate draft when URL changes (browser back/forward, chip clears).
  React.useEffect(() => {
    setDraft([filters.min_score ?? MIN, filters.max_score ?? MAX]);
  }, [filters.min_score, filters.max_score]);

  // On mount: if the URL came in empty but we have a persisted range,
  // promote it into the URL so the active filter is honoured by the
  // listJobs query and chip row. Runs once — subsequent URL changes
  // win via the rehydrate effect above.
  const restoredRef = React.useRef(false);
  React.useEffect(() => {
    if (restoredRef.current) return;
    restoredRef.current = true;
    if (filters.min_score != null || filters.max_score != null) return;
    const persisted = readPersistedRange();
    if (!persisted) return;
    filters.setScoreRange(persisted.min, persisted.max);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- mount-only restore
  }, []);

  const timerRef = React.useRef<ReturnType<typeof setTimeout> | null>(null);
  React.useEffect(() => () => {
    if (timerRef.current) clearTimeout(timerRef.current);
  }, []);

  const commit = React.useCallback(
    (next: [number, number]) => {
      if (timerRef.current) clearTimeout(timerRef.current);
      timerRef.current = setTimeout(() => {
        const [lo, hi] = next;
        const min = lo === MIN ? null : lo;
        const max = hi === MAX ? null : hi;
        filters.setScoreRange(min, max);
        writePersistedRange(min, max);
      }, DEBOUNCE_MS);
    },
    [filters],
  );

  const onValueChange = (vals: number[]) => {
    if (vals.length < 2) return;
    const next: [number, number] = [vals[0]!, vals[1]!];
    setDraft(next);
    commit(next);
  };

  const reset = () => {
    if (timerRef.current) clearTimeout(timerRef.current);
    setDraft([MIN, MAX]);
    filters.setScoreRange(null, null);
    writePersistedRange(null, null);
  };

  const active = filters.min_score != null || filters.max_score != null;
  const label = active
    ? `Score ${filters.min_score ?? MIN}-${filters.max_score ?? MAX}`
    : "Score 0-100";

  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label="Filter by score range"
          className={`inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-xs font-medium hover:bg-accent ${
            active ? "text-foreground" : "text-muted-foreground"
          }`}
        >
          {label}
          <ChevronDown className="size-3" />
        </button>
      </PopoverTrigger>
      <PopoverContent className="w-[calc(100vw-2rem)] p-3 sm:w-64">
        <div className="flex flex-col gap-3">
          <div className="flex items-center justify-between text-xs text-muted-foreground">
            <span className="font-medium text-foreground">Score</span>
            <span>
              {draft[0]} – {draft[1]}
            </span>
          </div>
          <Slider
            min={MIN}
            max={MAX}
            step={1}
            value={draft}
            onValueChange={onValueChange}
            aria-label="Score range"
            className="mt-1"
          />
          <div className="flex justify-between text-[10px] text-muted-foreground">
            <span>{MIN}</span>
            <span>{MAX}</span>
          </div>
          <div className="flex justify-end">
            <button
              type="button"
              onClick={reset}
              className="rounded px-2 py-1 text-xs text-muted-foreground hover:bg-accent"
            >
              Reset
            </button>
          </div>
          {noMatches && (
            <div
              role="status"
              aria-live="polite"
              className="mt-1 grid gap-1.5 border-t pt-2 text-[11px]"
            >
              <p className="text-destructive">
                No rows in this score window.
              </p>
              <div className="flex flex-wrap gap-1">
                <button
                  type="button"
                  onClick={reset}
                  className="rounded border px-2 py-1 text-xs font-medium text-foreground hover:bg-accent"
                >
                  Clear this filter
                </button>
                <button
                  type="button"
                  onClick={() => {
                    if (timerRef.current) clearTimeout(timerRef.current);
                    setDraft([MIN, MAX]);
                    writePersistedRange(null, null);
                    filters.reset();
                  }}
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
