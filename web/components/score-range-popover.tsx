"use client";

import { ChevronDown } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import type { JobsFilterControls } from "@/components/active-filter-chips";
import { Button } from "@/components/ui/button";
import type { Locale } from "@/i18n";
import { jobsCopy } from "@/lib/job-controls-copy";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

const MIN = 0;
const MAX = 100;

interface ScoreRangePopoverProps {
  locale: Locale;
  controls: JobsFilterControls;
  noMatches?: boolean;
}

/** Shared fields. The workbench applies its entire filter draft in one URL update. */
export function ScoreRangeFields({ locale, minDraft, maxDraft, onChange }: {
  locale: Locale;
  minDraft: string;
  maxDraft: string;
  onChange: (min: string, max: string) => void;
}) {
  const copy = jobsCopy(locale);
  return (
    <fieldset className="grid min-w-0 gap-1" aria-label={copy.scoreFilter}>
      <div className="flex items-center justify-between text-sm text-muted-foreground">
        <span className="font-medium text-foreground">{copy.score}</span>
        <span>
          <bdi dir="ltr">{minDraft || MIN}–{maxDraft || MAX}</bdi>
        </span>
      </div>
      <div className="flex items-center gap-2">
        <label className="flex min-w-0 flex-1 flex-col gap-1 text-sm text-muted-foreground">
          {copy.min}
          <Input
            type="number" step="any"
            inputMode="numeric"
            min={MIN}
            max={MAX}
            aria-label={copy.minimum}
            value={minDraft}
            onChange={(event) => {
              onChange(event.target.value, maxDraft);
            }}
          />
        </label>
        <span aria-hidden="true" className="pt-4 text-muted-foreground">
          –
        </span>
        <label className="flex min-w-0 flex-1 flex-col gap-1 text-sm text-muted-foreground">
          {copy.max}
          <Input
            type="number" step="any"
            inputMode="numeric"
            min={MIN}
            max={MAX}
            aria-label={copy.maximum}
            value={maxDraft}
            onChange={(event) => {
              onChange(minDraft, event.target.value);
            }}
          />
        </label>
      </div>
    </fieldset>
  );
}

export function ScoreRangePopover({ locale, controls, noMatches = false }: ScoreRangePopoverProps) {
  const copy = jobsCopy(locale);
  const { filter, updateParams, clearAll } = controls;
  const [minDraft, setMinDraft] = useState(() =>
    filter.min_score != null ? String(filter.min_score) : "",
  );
  const [maxDraft, setMaxDraft] = useState(() =>
    filter.max_score != null ? String(filter.max_score) : "",
  );
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(
    () => () => {
      if (timerRef.current) clearTimeout(timerRef.current);
    },
    [],
  );

  const active = filter.min_score != null || filter.max_score != null;
  const label = `${copy.score} ${filter.min_score ?? MIN}-${filter.max_score ?? MAX}`;

  function parseBound(raw: string): number | null {
    const trimmed = raw.trim();
    if (trimmed === "") return null;
    const parsed = Number(trimmed);
    if (!Number.isFinite(parsed)) return null;
    return Math.min(MAX, Math.max(MIN, Math.round(parsed)));
  }

  function commit(nextMin: string, nextMax: string) {
    if (timerRef.current) clearTimeout(timerRef.current);
    timerRef.current = setTimeout(() => {
      const min = parseBound(nextMin);
      const max = parseBound(nextMax);
      updateParams((params) => {
        if (min === null || min === MIN) {
          params.delete("min_score");
        } else {
          params.set("min_score", String(min));
        }
        if (max === null || max === MAX) {
          params.delete("max_score");
        } else {
          params.set("max_score", String(max));
        }
        params.delete("page");
      });
    }, 200);
  }

  function reset() {
    if (timerRef.current) clearTimeout(timerRef.current);
    setMinDraft("");
    setMaxDraft("");
    updateParams((params) => {
      params.delete("min_score");
      params.delete("max_score");
      params.delete("page");
    });
  }

  return (
    <Popover>
      <PopoverTrigger
        data-testid="score-range-popover-trigger"
        aria-label={copy.scoreFilter}
        className={`inline-flex min-h-11 items-center gap-1 rounded-md border px-2.5 py-1 text-xs font-medium hover:bg-accent ${
          active ? "text-foreground" : "text-muted-foreground"
        }`}
      >
        {label}
        <ChevronDown className="size-3" />
      </PopoverTrigger>
      <PopoverContent dir={locale === "he" ? "rtl" : "ltr"} className="w-64 p-3" align="start">
        <div className="flex flex-col gap-3">
          <ScoreRangeFields locale={locale} minDraft={minDraft} maxDraft={maxDraft}
            onChange={(min, max) => {
              setMinDraft(min);
              setMaxDraft(max);
              commit(min, max);
            }} />
          <div className="flex justify-between text-[10px] text-muted-foreground">
            <span>{MIN}</span>
            <span>{MAX}</span>
          </div>
          <div className="flex justify-end">
            <Button variant="ghost"
              type="button"
              onClick={reset}
              className="h-auto min-h-11 whitespace-normal rounded px-2 py-1 text-xs text-muted-foreground hover:bg-accent"
            >
              {copy.reset}
            </Button>
          </div>
          {noMatches ? (
            <div
              role="status"
              aria-live="polite"
              className="mt-1 grid gap-1.5 border-t pt-2 text-[11px]"
            >
              <p className="text-destructive">{copy.noScore}</p>
              <div className="flex flex-wrap gap-1">
                <Button variant="ghost"
                  type="button"
                  onClick={reset}
                  className="h-auto min-h-11 whitespace-normal rounded border px-2 py-1 text-xs font-medium text-foreground hover:bg-accent"
                >
                  {copy.clearOne}
                </Button>
                <Button variant="ghost"
                  type="button"
                  onClick={clearAll}
                  className="h-auto min-h-11 whitespace-normal rounded border px-2 py-1 text-xs font-medium text-foreground hover:bg-accent"
                >
                  {copy.clearFilters}
                </Button>
              </div>
            </div>
          ) : null}
        </div>
      </PopoverContent>
    </Popover>
  );
}
