"use client";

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
  "action",
  "work_type",
  "min_score",
  "max_score",
  "archived",
  "posted_from",
  "posted_to",
  "collected_from",
  "collected_to",
  "page",
  "job",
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

function buildChips(controls: JobsFilterControls): Chip[] {
  const { filter, updateParams } = controls;
  const chips: Chip[] = [];

  if (filter.action && filter.action !== "open") {
    chips.push({
      key: "action",
      label: `action: ${filter.action}`,
      onClear: () => updateParams(setParam("action", null)),
    });
  }
  if (filter.min_score != null || filter.max_score != null) {
    const lo = filter.min_score ?? 0;
    const hi = filter.max_score ?? 100;
    chips.push({
      key: "score",
      label: `score ${lo}–${hi}`,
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
      label: `type: ${filter.work_type}`,
      onClear: () => updateParams(setParam("work_type", null)),
    });
  }
  if (filter.posted_from) {
    const hours = Math.round((Date.now() - Date.parse(filter.posted_from)) / 3600_000);
    const label =
      hours <= 24 ? "24h" : hours <= 24 * 7 ? "7d" : hours <= 24 * 30 ? "30d" : `${hours}h`;
    chips.push({
      key: "posted_from",
      label: `posted: ${label}`,
      onClear: () => updateParams(setParam("posted_from", null)),
    });
  }
  if (filter.collected_from) {
    const hours = Math.round((Date.now() - Date.parse(filter.collected_from)) / 3600_000);
    const label =
      hours <= 24 ? "24h" : hours <= 24 * 7 ? "7d" : hours <= 24 * 30 ? "30d" : `${hours}h`;
    chips.push({
      key: "collected_from",
      label: `collected: ${label}`,
      onClear: () => updateParams(setParam("collected_from", null)),
    });
  }
  if (filter.company) {
    chips.push({
      key: "company",
      label: `company: ${filter.company}`,
      onClear: () => updateParams(setParam("company", null)),
    });
  }
  if (filter.source) {
    chips.push({
      key: "source",
      label: `source: ${filter.source}`,
      onClear: () => updateParams(setParam("source", null)),
    });
  }
  if (filter.archived != null) {
    chips.push({
      key: "archived",
      label: filter.archived ? "archived" : "not archived",
      onClear: () => updateParams(setParam("archived", null)),
    });
  }
  if (filter.q) {
    chips.push({
      key: "q",
      label: `search: "${filter.q}"`,
      onClear: () => updateParams(setParam("q", null)),
    });
  }
  return chips;
}

export function ActiveFilterChips({ controls }: { controls: JobsFilterControls }) {
  const chips = buildChips(controls);
  if (chips.length === 0) return null;

  return (
    <div
      role="region"
      aria-label="Active filters"
      className="flex flex-wrap items-center gap-1 text-xs"
    >
      {chips.map((chip) => (
        <span
          key={chip.key}
          className="inline-flex items-center gap-1 rounded-md border bg-muted/50 px-2 py-0.5 text-muted-foreground"
        >
          {chip.label}
          <button
            type="button"
            aria-label={`Clear ${chip.key}`}
            className="rounded-md p-0.5 hover:bg-accent"
            onClick={chip.onClear}
          >
            <X className="size-3" />
          </button>
        </span>
      ))}
      {chips.length >= 2 && (
        <button
          type="button"
          className="ml-1 rounded px-1.5 py-0.5 text-muted-foreground underline-offset-2 hover:underline"
          onClick={controls.clearAll}
        >
          Clear all
        </button>
      )}
    </div>
  );
}
