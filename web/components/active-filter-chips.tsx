"use client";

import { Button } from "@/components/ui/button";
import { formatDate, t, type Locale } from "@/i18n";
import { jobsLabels } from "@/lib/jobs-refinement";
import { jobsCopy } from "@/lib/job-controls-copy";
import { X } from "lucide-react";

import type { JobFilter } from "@/lib/job-filters";

interface Chip {
  key: string;
  label: string;
  onClear: () => void;
}

export interface JobsFilterControls {
  filter: JobFilter;
  updateParams: (mutate: (params: URLSearchParams) => void) => void;
  clearAll: () => void;
}

/** Drop every active filter param, matching `?` cleanup used by the page. */
const FILTER_PARAM_KEYS = [
  "q",
  "role",
  "location",
  "company",
  "source",
  "action",
  "work_type",
  "min_score",
  "max_score",
  "archived",
  "closed",
  "posted_from",
  "posted_to",
  "collected_from",
  "collected_to",
  "page",
  "job",
  "detail",
] as const;

function setParam(key: string, value: string | null) {
  return (params: URLSearchParams) => {
    if (value === null || value === "") {
      params.delete(key);
    } else {
      params.set(key, value);
    }
    if (key !== "page") {
      params.delete("page");
    }
  };
}

export function clearAllFilterParams(params: URLSearchParams) {
  for (const key of FILTER_PARAM_KEYS) {
    params.delete(key);
  }
}

// The server datetime adapter accepts numeric Unix seconds or milliseconds
// in addition to ISO dates. Never let an invalid URL value crash the grid;
// keep its original text visible so the user can still remove the filter.
function formatFilterDate(locale: Locale, value: string): string {
  const numeric = value.trim() === "" ? NaN : Number(value);
  const date = Number.isFinite(numeric)
    ? new Date(Math.abs(numeric) <= 20_000_000_000 ? numeric * 1000 : numeric)
    : new Date(value);
  return Number.isFinite(date.getTime())
    ? formatDate(locale, date, { day: "numeric", month: "short", year: "numeric" })
    : value;
}

function buildChips(controls: JobsFilterControls, locale: Locale): Chip[] {
  const copy = jobsCopy(locale);
  const { filter, updateParams } = controls;
  const chips: Chip[] = [];

  if (filter.action) {
    chips.push({
      key: "action",
      label: `${t(locale, "jobs.filters.actionLabel")}: ${t(locale, `jobs.status.${filter.action}`)}`,
      onClear: () => updateParams(setParam("action", null)),
    });
  }
  if (filter.min_score != null || filter.max_score != null) {
    const lo = filter.min_score ?? 0;
    const hi = filter.max_score ?? 100;
    chips.push({
      key: "score",
      label: `${copy.score} ${lo}–${hi}`,
      onClear: () =>
        updateParams((params) => {
          params.delete("min_score");
          params.delete("max_score");
          params.delete("page");
        }),
    });
  }
  if (filter.work_type) {
    chips.push({
      key: "work_type",
      label: `${t(locale, "jobs.filters.workTypeLabel")}: ${t(locale, `jobs.workType.${filter.work_type}`)}`,
      onClear: () => updateParams(setParam("work_type", null)),
    });
  }
  if (filter.posted_from) {
    const label = formatFilterDate(locale, filter.posted_from);
    chips.push({
      key: "posted_from",
      label: `${t(locale, "jobs.columns.posted")}: ${label}`,
      onClear: () => updateParams(setParam("posted_from", null)),
    });
  }
  if (filter.collected_from) {
    const label = formatFilterDate(locale, filter.collected_from);
    chips.push({
      key: "collected_from",
      label: `${copy.collected}: ${label}`,
      onClear: () => updateParams(setParam("collected_from", null)),
    });
  }
  for (const key of ["posted_to", "collected_to"] as const) {
    const value = filter[key];
    if (value) {
      const caption = key === "posted_to" ? t(locale, "jobs.columns.posted") : copy.collected;
      chips.push({
        key,
        label: `${caption} ${jobsLabels(locale).until} ${formatFilterDate(locale, value)}`,
        onClear: () => updateParams(setParam(key, null)),
      });
    }
  }
  for (const key of ["role", "location"] as const) {
    if (filter[key]) {
      chips.push({
        key,
        label: `${t(locale, `jobs.columns.${key}`)}: ${filter[key]}`,
        onClear: () => updateParams(setParam(key, null)),
      });
    }
  }
  if (filter.company) {
    chips.push({
      key: "company",
      label: `${t(locale, "jobs.columns.company")}: ${filter.company}`,
      onClear: () => updateParams(setParam("company", null)),
    });
  }
  if (filter.source) {
    chips.push({
      key: "source",
      label: `${t(locale, "jobs.columns.source")}: ${filter.source}`,
      onClear: () => updateParams(setParam("source", null)),
    });
  }
  if (filter.archived != null) {
    chips.push({
      key: "archived",
      label: filter.archived ? t(locale, "applications.archivedBadge") : copy.notArchived,
      onClear: () => updateParams(setParam("archived", null)),
    });
  }
  if (filter.closed != null) {
    chips.push({
      key: "closed",
      label: filter.closed ? t(locale, "jobs.closedAtSource") : copy.notClosed,
      onClear: () => updateParams(setParam("closed", null)),
    });
  }
  if (filter.q) {
    chips.push({
      key: "q",
      label: `${t(locale, "jobs.filters.searchLabel")}: "${filter.q}"`,
      onClear: () => updateParams(setParam("q", null)),
    });
  }
  return chips;
}

export function ActiveFilterChips({ controls, locale }: { controls: JobsFilterControls; locale: Locale }) {
  const copy = jobsCopy(locale);
  const chips = buildChips(controls, locale);
  if (chips.length === 0) return null;

  return (
    <div
      role="region"
      aria-label={copy.active}
      className="flex flex-wrap items-center gap-1 text-xs"
    >
      {chips.map((chip) => (
        <Button key={chip.key} variant="ghost" type="button" className="jobs-chip"
          aria-label={`${copy.remove}: ${chip.label}`} onClick={chip.onClear}>
          <bdi>{chip.label}</bdi><X className="size-3.5" aria-hidden="true" />
        </Button>
      ))}
      <Button variant="ghost" type="button" className="jobs-clear" onClick={controls.clearAll}>
        {jobsLabels(locale).clear}
      </Button>
    </div>
  );
}
