"use client";

import { Calendar, ChevronDown } from "lucide-react";
import { useMemo } from "react";

import type { JobsFilterControls } from "@/components/active-filter-chips";
import { Button } from "@/components/ui/button";
import { formatDate, type Locale } from "@/i18n";
import { jobsCopy } from "@/lib/job-controls-copy";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

const PRESETS: readonly { label: "day" | "week" | "month"; hours: number }[] = [
  { label: "day", hours: 24 },
  { label: "week", hours: 24 * 7 },
  { label: "month", hours: 24 * 30 },
] as const;

function hoursAgoISO(hours: number): string {
  return new Date(Date.now() - hours * 3600_000).toISOString();
}

function matchPreset(iso: string | null): number | null {
  if (!iso) return null;
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return null;
  const hours = (Date.now() - t) / 3600_000;
  for (const preset of PRESETS) {
    if (Math.abs(preset.hours - hours) <= 1) return preset.hours;
  }
  return null;
}

function formatShort(locale: Locale, iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return formatDate(locale, date, { year: "numeric", month: "short", day: "numeric" });
}

function triggerLabel(locale: Locale, iso: string | null): string {
  const copy = jobsCopy(locale);
  if (!iso) return copy.anyTime;
  const hours = matchPreset(iso);
  const preset = PRESETS.find((item) => item.hours === hours);
  return preset ? copy[preset.label] : `${formatShort(locale, iso)}+`;
}

/** YYYY-MM-DD for the native date input from an ISO timestamp. */
function toInputDate(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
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
    <Button variant="ghost"
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={`h-auto min-h-11 whitespace-normal rounded px-2 py-1 text-xs transition-colors ${
        active
          ? "bg-primary text-primary-foreground"
          : "text-muted-foreground hover:bg-accent"
      }`}
    >
      {label}
    </Button>
  );
}

/** Presets use rolling windows. A picked date starts at local midnight. */
export function PostedAfterFields({ locale, value, setPostedAfter }: {
  locale: Locale;
  value?: string | null;
  setPostedAfter: (iso: string | null) => void;
}) {
  const copy = jobsCopy(locale);
  const activePreset = matchPreset(value ?? null);
  const active = value != null;
  const inputValue = useMemo(
    () => (active && activePreset === null ? toInputDate(value!) : ""),
    [active, activePreset, value],
  );

  function onPickDate(value: string) {
    if (!value) {
      setPostedAfter(null);
      return;
    }
    const [year, month, day] = value.split("-").map(Number);
    if (!year || !month || !day) return;
    setPostedAfter(new Date(year, month - 1, day).toISOString());
  }

  return (
    <fieldset className="grid min-w-0 gap-2" aria-label={copy.dateFilter}>
      <div className="flex flex-wrap gap-1">
        <PresetButton label={copy.any} active={!active} onClick={() => setPostedAfter(null)} />
        {PRESETS.map((preset) => (
          <PresetButton
            key={preset.hours}
            label={copy[preset.label]}
            active={activePreset === preset.hours}
            onClick={() => setPostedAfter(hoursAgoISO(preset.hours))}
          />
        ))}
      </div>
      <div className="border-t pt-2">
        <label className="flex flex-col gap-1 px-1 pb-1 text-sm text-muted-foreground">
          {copy.custom}
          <Input
            type="date"
            aria-label={copy.dateInput}
            value={inputValue}
            max={toInputDate(new Date().toISOString())}
            onChange={(event) => onPickDate(event.target.value)}
          />
        </label>
      </div>
    </fieldset>
  );
}

interface PostedAfterPopoverProps {
  locale: Locale;
  controls: JobsFilterControls;
  noMatches?: boolean;
}

export function PostedAfterPopover({ locale, controls, noMatches = false }: PostedAfterPopoverProps) {
  const copy = jobsCopy(locale);
  const { filter, updateParams, clearAll } = controls;
  const active = filter.posted_from != null;
  const label = triggerLabel(locale, filter.posted_from ?? null);

  function setPostedAfter(iso: string | null) {
    updateParams((params) => {
      if (iso === null) {
        params.delete("posted_from");
      } else {
        params.set("posted_from", iso);
      }
      params.delete("page");
    });
  }

  return (
    <Popover>
      <PopoverTrigger
        data-testid="posted-after-popover-trigger"
        aria-label={copy.dateFilter}
        className={`inline-flex min-h-11 items-center gap-1 rounded-md border px-2.5 py-1 text-xs font-medium hover:bg-accent ${
          active ? "text-foreground" : "text-muted-foreground"
        }`}
      >
        <Calendar className="size-3" />
        {label}
        <ChevronDown className="size-3" />
      </PopoverTrigger>
      <PopoverContent dir={locale === "he" ? "rtl" : "ltr"} className="w-64 p-2" align="start">
        <div className="flex flex-col gap-2">
          <PostedAfterFields locale={locale} value={filter.posted_from} setPostedAfter={setPostedAfter} />
          {active ? (
            <div className="flex justify-end border-t pt-2">
              <Button variant="ghost"
                type="button"
                onClick={() => setPostedAfter(null)}
                className="h-auto min-h-11 whitespace-normal rounded px-2 py-1 text-xs text-muted-foreground hover:bg-accent"
              >
                {copy.clear}
              </Button>
            </div>
          ) : null}
          {noMatches ? (
            <div
              role="status"
              aria-live="polite"
              className="grid gap-1.5 border-t px-1 pb-1 pt-2 text-[11px]"
            >
              <p className="text-destructive">{copy.noDate}</p>
              <div className="flex flex-wrap gap-1">
                <Button variant="ghost"
                  type="button"
                  onClick={() => setPostedAfter(null)}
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
