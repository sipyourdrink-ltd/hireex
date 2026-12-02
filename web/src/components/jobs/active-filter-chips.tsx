/* Chip row rendered below the toolbar showing every currently-active filter.
 * Each chip has an × that clears that field; a "Clear all" button appears
 * when two or more filters are active. Source of truth is `useJobsFilters()`
 * — no local state. */
"use client";

import { X } from "lucide-react";

import type { ActionPill } from "@/hooks/use-jobs-filters";
import type { useJobsFilters } from "@/hooks/use-jobs-filters";

type JobsFilters = ReturnType<typeof useJobsFilters>;

// User-facing action vocabulary. The API token "next" is surfaced as
// "Queued" everywhere a human reads it (badge, chip, pill) so the label
// matches the mental model of an active triage queue.
const ACTION_LABELS: Record<ActionPill, string> = {
  all: "All",
  open: "Open",
  applied: "Applied",
  skipped: "Skipped",
  next: "Queued",
  interview: "Interview",
  offer: "Offer",
  rejected: "Rejected",
  archived: "Archived",
};

interface Chip {
  key: string;
  label: string;
  onClear: () => void;
}

function buildChips(filters: JobsFilters): Chip[] {
  const chips: Chip[] = [];

  if (filters.action !== "open" && filters.action !== "all") {
    chips.push({
      key: "action",
      label: `action: ${ACTION_LABELS[filters.action]}`,
      onClear: () => filters.setAction("open"),
    });
  }
  if (filters.remote_only) {
    chips.push({
      key: "remote_only",
      label: "remote only",
      onClear: () => filters.setRemoteOnly(false),
    });
  }
  if (filters.min_score != null || filters.max_score != null) {
    const lo = filters.min_score ?? 0;
    const hi = filters.max_score ?? 100;
    chips.push({
      key: "score",
      label: `score ${lo}–${hi}`,
      onClear: () => filters.setScoreRange(null, null),
    });
  }
  if (filters.work_type_in.length > 0) {
    chips.push({
      key: "work_type_in",
      label: `type: ${filters.work_type_in.join(",")}`,
      onClear: () => filters.setWorkTypeIn([]),
    });
  }
  if (filters.posted_after) {
    const hours = Math.round(
      (Date.now() - Date.parse(filters.posted_after)) / (3600 * 1000),
    );
    const label = hours <= 24 ? "24h" : hours <= 24 * 7 ? "7d" : hours <= 24 * 30 ? "30d" : `${hours}h`;
    chips.push({
      key: "posted_after",
      label: `posted: ${label}`,
      onClear: () => filters.setPostedAfter(null),
    });
  }
  if (filters.collected_after) {
    const hours = Math.round(
      (Date.now() - Date.parse(filters.collected_after)) / (3600 * 1000),
    );
    const label = hours <= 24 ? "24h" : hours <= 24 * 7 ? "7d" : hours <= 24 * 30 ? "30d" : `${hours}h`;
    chips.push({
      key: "collected_after",
      label: `collected: ${label}`,
      onClear: () => filters.setCollectedAfter(null),
    });
  }
  if (filters.company_in.length > 0) {
    chips.push({
      key: "company_in",
      label: `company: ${filters.company_in.length}`,
      onClear: () => filters.setCompanyIn([]),
    });
  }
  if (filters.country_in.length > 0) {
    const label =
      filters.country_in.length <= 2
        ? `country: ${filters.country_in.join(", ")}`
        : `country: ${filters.country_in.length}`;
    chips.push({
      key: "country_in",
      label,
      onClear: () => filters.setCountryIn([]),
    });
  }
  if (filters.source_in.length > 0) {
    const label =
      filters.source_in.length <= 2
        ? `source: ${filters.source_in.join(", ")}`
        : `source: ${filters.source_in.length}`;
    chips.push({
      key: "source_in",
      label,
      onClear: () => filters.setSourceIn([]),
    });
  }
  if (filters.is_archived != null) {
    chips.push({
      key: "is_archived",
      label: filters.is_archived ? "archived" : "not archived",
      onClear: () => filters.setIsArchived(null),
    });
  }
  if (filters.q) {
    chips.push({
      key: "q",
      label: `search: "${filters.q}"`,
      onClear: () => filters.setQ(""),
    });
  }
  return chips;
}

export function ActiveFilterChips({ filters }: { filters: JobsFilters }) {
  const chips = buildChips(filters);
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
          onClick={filters.reset}
        >
          Clear all
        </button>
      )}
    </div>
  );
}
