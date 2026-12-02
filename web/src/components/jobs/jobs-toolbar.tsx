/* Toolbar for /jobs: hosts every filter control (remote toggle, score range,
 * action pills, work-type facet, free-text, posting-age, …). The toolbar
 * itself is state-less — every control reads and writes through
 * `useJobsFilters()` so the URL is always the single source of truth.
 *
 * Controls are added one commit at a time; new items hook in here. */
"use client";

import { ChevronDown, Search, SlidersHorizontal } from "lucide-react";
import type { RefObject } from "react";
import { useEffect, useState } from "react";

import { ActiveFilterChips } from "@/components/jobs/active-filter-chips";
import { CollectedAfterPopover } from "@/components/jobs/collected-after-popover";
import { PostedAfterPopover } from "@/components/jobs/posted-after-popover";
import { ScoreRangePopover } from "@/components/jobs/score-range-popover";
import {
  Drawer,
  DrawerContent,
  DrawerDescription,
  DrawerHeader,
  DrawerTitle,
} from "@/components/ui/drawer";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { Toggle } from "@/components/ui/toggle";
import type { ActionPill, WorkType } from "@/hooks/use-jobs-filters";
import type { useJobsFilters } from "@/hooks/use-jobs-filters";

type JobsFilters = ReturnType<typeof useJobsFilters>;

const WORK_TYPES: readonly { value: WorkType; label: string }[] = [
  { value: "REMOTE", label: "Remote" },
  { value: "HYBRID", label: "Hybrid" },
  { value: "ONSITE", label: "Onsite" },
  { value: "UNKNOWN", label: "Unknown" },
] as const;

interface JobsToolbarProps {
  filters: JobsFilters;
  /** Optional count per action pill; absent keys render without a count. */
  actionCounts?: Partial<Record<ActionPill, number>>;
  /** Optional count per work-type value; absent keys render without a count. */
  workTypeCounts?: Partial<Record<WorkType, number>>;
  /** Country name -> count (top-30 by count, from /jobs/facets). Absent
   *  or empty list hides the CountryFilter control. */
  countryCounts?: { value: string; count: number }[];
  /** Source/provider name -> count (one per registered adapter with
   *  rows, from /jobs/facets). Absent or empty hides the SourceFilter. */
  sourceCounts?: { value: string; count: number }[];
  /** Forwarded to the free-text search input so the command palette's
   *  "Focus search" action (and the `/` shortcut) can refocus it. */
  searchInputRef?: RefObject<HTMLInputElement | null>;
  /** When set, the action-pills row is hidden — the parent route has
   *  already committed to an action (e.g. ``/applied``) and we don't want
   *  the user accidentally flipping away. All other filter controls keep
   *  working. */
  lockAction?: boolean;
  /** True when the table query settled with zero rows under the current
   *  filter set. Forwarded to each scoped popover so it can render an
   *  in-popover "Clear this filter / Clear all filters" rescue footer
   *  rather than leaving the user staring at a dead-end empty state.
   *  Defaults to false so the existing render path is unchanged when
   *  the parent does not pass the flag. */
  noMatches?: boolean;
}

const ACTION_PILLS: readonly { key: ActionPill; label: string }[] = [
  { key: "open", label: "Open" },
  { key: "applied", label: "Applied" },
  { key: "skipped", label: "Skipped" },
  { key: "next", label: "Queued" },
  { key: "interview", label: "Interview" },
  { key: "offer", label: "Offer" },
  { key: "rejected", label: "Rejected" },
  { key: "archived", label: "Archived" },
  { key: "all", label: "All" },
] as const;

export function JobsToolbar({
  filters,
  actionCounts,
  workTypeCounts,
  countryCounts,
  sourceCounts,
  searchInputRef,
  lockAction = false,
  noMatches = false,
}: JobsToolbarProps) {
  // Mobile (<sm): search takes full width; every other filter collapses
  // into a "Filters" bottom-sheet behind a single button that surfaces an
  // active-count badge. Desktop (≥sm): byte-identical two-row layout —
  // control row (pills / search / facets / score / posting age) stacked
  // above the active-filter chips.
  const [mobileFiltersOpen, setMobileFiltersOpen] = useState(false);
  return (
    <div className="flex w-full flex-col gap-2">
      {/* Mobile row: full-width search + Filters button. Hidden from sm+. */}
      <div className="flex items-center gap-2 sm:hidden">
        <FreeTextSearch
          filters={filters}
          inputRef={searchInputRef}
          fullWidth
        />
        <button
          type="button"
          aria-label="Open filters"
          onClick={() => setMobileFiltersOpen(true)}
          className="relative inline-flex min-h-11 shrink-0 items-center gap-1.5 rounded-md border px-3 text-sm font-medium text-foreground hover:bg-accent"
        >
          <SlidersHorizontal className="size-4" />
          <span>Filters</span>
          {filters.activeCount > 0 && (
            <span className="min-w-5 rounded-full bg-primary px-1.5 text-center text-[11px] font-semibold leading-5 text-primary-foreground">
              {filters.activeCount}
            </span>
          )}
        </button>
      </div>

      {/* Desktop row: every control in line (original layout). */}
      <div className="hidden flex-wrap items-center gap-2 sm:flex">
        {!lockAction && (
          <>
            <ActionPills filters={filters} counts={actionCounts} />
            <div className="mx-1 h-4 w-px bg-border" aria-hidden="true" />
          </>
        )}
        <FreeTextSearch filters={filters} inputRef={searchInputRef} />
        <RemoteOnlyToggle filters={filters} />
        <WorkTypeFilter filters={filters} counts={workTypeCounts} />
        <CountryFilter filters={filters} options={countryCounts ?? []} />
        <SourceFilter filters={filters} options={sourceCounts ?? []} />
        <PostedAfterPopover filters={filters} noMatches={noMatches} />
        <CollectedAfterPopover filters={filters} noMatches={noMatches} />
        <ScoreRangePopover filters={filters} noMatches={noMatches} />
        <FreshnessToggle filters={filters} />
      </div>
      <ActiveFilterChips filters={filters} />

      {/* Mobile-only filter bottom-sheet. Hosts every non-search control
          the desktop toolbar shows — stacked vertically with ≥44px tap
          targets. Active filters still chip below the trigger row. */}
      <Drawer open={mobileFiltersOpen} onOpenChange={setMobileFiltersOpen}>
        <DrawerContent className="max-h-[85vh]">
          <DrawerHeader>
            <DrawerTitle>Filters</DrawerTitle>
            <DrawerDescription>
              {filters.activeCount === 0
                ? "No filters active."
                : `${filters.activeCount} filter${filters.activeCount === 1 ? "" : "s"} active.`}
            </DrawerDescription>
          </DrawerHeader>
          <div className="flex flex-col gap-3 overflow-y-auto px-4 pb-6">
            {!lockAction && (
              <section className="flex flex-col gap-2">
                <h3 className="font-mono text-[10px] uppercase tracking-[0.12em] text-muted-foreground">
                  Action
                </h3>
                <ActionPills filters={filters} counts={actionCounts} />
              </section>
            )}
            <section className="flex flex-wrap items-center gap-2 py-1">
              <RemoteOnlyToggle filters={filters} />
              <FreshnessToggle filters={filters} />
            </section>
            <section className="flex flex-wrap gap-2">
              <WorkTypeFilter filters={filters} counts={workTypeCounts} />
              <CountryFilter filters={filters} options={countryCounts ?? []} />
              <SourceFilter filters={filters} options={sourceCounts ?? []} />
            </section>
            <section className="flex flex-wrap gap-2">
              <PostedAfterPopover filters={filters} noMatches={noMatches} />
              <CollectedAfterPopover filters={filters} noMatches={noMatches} />
              <ScoreRangePopover filters={filters} noMatches={noMatches} />
            </section>
            <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t pt-3">
              <button
                type="button"
                onClick={() => filters.reset()}
                className="inline-flex min-h-11 items-center rounded-md px-3 text-sm text-muted-foreground hover:bg-accent"
              >
                Clear all
              </button>
              <button
                type="button"
                onClick={() => setMobileFiltersOpen(false)}
                className="inline-flex min-h-11 items-center rounded-md bg-primary px-4 text-sm font-medium text-primary-foreground"
              >
                Done
              </button>
            </div>
          </div>
        </DrawerContent>
      </Drawer>
    </div>
  );
}

function FreeTextSearch({
  filters,
  inputRef,
  fullWidth = false,
}: {
  filters: JobsFilters;
  inputRef?: RefObject<HTMLInputElement | null>;
  /** Mobile flow: the search owns the row — min-h-11 for a 44px touch
   *  target + flex-1 so it eats every pixel left over from the Filters
   *  button. Desktop leaves the fixed w-44 so the toolbar doesn't shift
   *  layout on every keystroke. */
  fullWidth?: boolean;
}) {
  // Local state for snappy typing; setQ in the hook is already 200ms-debounced
  // to the URL but we still want the input itself to feel instant.
  const [value, setValue] = useState(filters.q);
  useEffect(() => {
    setValue(filters.q);
  }, [filters.q]);

  return (
    <div
      className={`inline-flex items-center gap-1 rounded-md border px-2 text-xs text-muted-foreground focus-within:ring-1 focus-within:ring-ring ${
        fullWidth ? "min-h-11 flex-1 py-1.5 text-sm" : "py-1"
      }`}
    >
      <Search className={fullWidth ? "size-4" : "size-3"} />
      <input
        ref={inputRef}
        type="search"
        aria-label="Search jobs"
        placeholder="Search title or company"
        className={`bg-transparent outline-none placeholder:text-muted-foreground/60 ${
          fullWidth ? "w-full" : "w-44"
        }`}
        value={value}
        onChange={(e) => {
          setValue(e.target.value);
          filters.setQ(e.target.value);
        }}
      />
    </div>
  );
}

function WorkTypeFilter({
  filters,
  counts,
}: {
  filters: JobsFilters;
  counts?: Partial<Record<WorkType, number>>;
}) {
  const selected = new Set(filters.work_type_in);
  const label =
    filters.work_type_in.length === 0
      ? "Work type"
      : filters.work_type_in.length === WORK_TYPES.length
        ? "All types"
        : `${filters.work_type_in.length} types`;

  const toggle = (v: WorkType) => {
    const next = new Set(selected);
    if (next.has(v)) next.delete(v);
    else next.add(v);
    filters.setWorkTypeIn([...next]);
  };

  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          className="inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-xs font-medium text-muted-foreground hover:bg-accent"
        >
          {label}
          <ChevronDown className="size-3" />
        </button>
      </PopoverTrigger>
      <PopoverContent className="w-[calc(100vw-2rem)] sm:w-48">
        <div className="grid gap-1">
          {WORK_TYPES.map((wt) => {
            const active = selected.has(wt.value);
            const count = counts?.[wt.value];
            return (
              <label
                key={wt.value}
                className="flex cursor-pointer items-center justify-between gap-2 rounded px-1.5 py-1 text-xs hover:bg-accent"
              >
                <span className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    className="accent-primary"
                    checked={active}
                    onChange={() => toggle(wt.value)}
                  />
                  {wt.label}
                </span>
                {count != null && (
                  <span className="rounded-full bg-muted px-1.5 text-[10px] text-muted-foreground">
                    {count}
                  </span>
                )}
              </label>
            );
          })}
          {filters.work_type_in.length > 0 && (
            <button
              type="button"
              className="mt-1 rounded px-1.5 py-1 text-left text-xs text-muted-foreground hover:bg-accent"
              onClick={() => filters.setWorkTypeIn([])}
            >
              Clear
            </button>
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}

function ActionPills({
  filters,
  counts,
}: {
  filters: JobsFilters;
  counts?: Partial<Record<ActionPill, number>>;
}) {
  return (
    <div
      role="group"
      aria-label="Filter by action"
      className="flex flex-wrap items-center gap-1"
    >
      {ACTION_PILLS.map((pill) => {
        const active = filters.action === pill.key;
        const count = counts?.[pill.key];
        return (
          <button
            key={pill.key}
            type="button"
            aria-pressed={active}
            onClick={() => filters.setAction(pill.key)}
            className={`inline-flex min-h-8 items-center gap-1 rounded-md border px-2.5 py-1.5 text-xs font-medium transition-colors ${
              active
                ? "border-primary bg-primary text-primary-foreground"
                : "border-border bg-background text-muted-foreground hover:bg-accent"
            }`}
          >
            {pill.label}
            {count != null && (
              <span
                className={`rounded-md px-1.5 text-[10px] ${
                  active ? "bg-background/20" : "bg-accent/70"
                }`}
              >
                {count}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}

function RemoteOnlyToggle({ filters }: { filters: JobsFilters }) {
  const id = "jobs-remote-only";
  return (
    <label
      htmlFor={id}
      className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium text-muted-foreground hover:bg-accent"
    >
      <input
        id={id}
        type="checkbox"
        className="accent-primary"
        checked={filters.remote_only}
        onChange={(e) => filters.setRemoteOnly(e.target.checked)}
      />
      Remote only
    </label>
  );
}

/** Country facet multi-select. Options come from /jobs/facets (top-30 by
 *  count). Includes a type-to-filter search and quick "All" / "None"
 *  actions so the user can flip between "see everything" and an
 *  empty set without clicking each checkbox. */
function CountryFilter({
  filters,
  options,
}: {
  filters: JobsFilters;
  options: { value: string; count: number }[];
}) {
  const [query, setQuery] = useState("");
  const selected = new Set(filters.country_in);
  const total = options.length;

  // When a stored selection is not in the current facet list (e.g. the
  // location has 0 rows now), keep it listed at the bottom so the user
  // can still clear it.
  const merged = [
    ...options,
    ...filters.country_in
      .filter((c) => !options.some((o) => o.value === c))
      .map((value) => ({ value, count: 0 })),
  ];
  const filtered = query.trim()
    ? merged.filter((o) =>
        o.value.toLowerCase().includes(query.trim().toLowerCase()),
      )
    : merged;

  const label =
    filters.country_in.length === 0
      ? total > 0
        ? "Country"
        : "Country"
      : filters.country_in.length === 1
        ? filters.country_in[0]
        : `${filters.country_in.length} countries`;

  const toggle = (v: string) => {
    const next = new Set(selected);
    if (next.has(v)) next.delete(v);
    else next.add(v);
    filters.setCountryIn([...next]);
  };

  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          className="inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-xs font-medium text-muted-foreground hover:bg-accent"
          aria-label="Filter by country"
        >
          {label}
          <ChevronDown className="size-3" />
        </button>
      </PopoverTrigger>
      <PopoverContent className="w-[calc(100vw-2rem)] p-0 sm:w-64">
        <div className="border-b px-2 py-1.5">
          <div className="flex items-center gap-2">
            <Search className="size-3 text-muted-foreground" aria-hidden />
            <input
              type="text"
              placeholder="Search countries…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              className="flex-1 bg-transparent text-xs outline-none placeholder:text-muted-foreground"
            />
          </div>
        </div>
        <div className="flex items-center justify-between gap-2 border-b px-2 py-1 text-[11px] text-muted-foreground">
          <button
            type="button"
            className="hover:text-foreground"
            onClick={() =>
              filters.setCountryIn(merged.map((o) => o.value))
            }
          >
            Select all {total ? `(${total})` : ""}
          </button>
          <button
            type="button"
            className="hover:text-foreground"
            onClick={() => filters.setCountryIn([])}
          >
            Clear
          </button>
        </div>
        <div className="max-h-64 overflow-y-auto p-1">
          {filtered.length === 0 ? (
            <div className="px-2 py-3 text-center text-[11px] text-muted-foreground">
              No matches
            </div>
          ) : (
            filtered.map((o) => {
              const active = selected.has(o.value);
              return (
                <label
                  key={o.value}
                  className="flex cursor-pointer items-center justify-between gap-2 rounded px-1.5 py-1 text-xs hover:bg-accent"
                >
                  <span className="flex items-center gap-2 truncate">
                    <input
                      type="checkbox"
                      className="accent-primary"
                      checked={active}
                      onChange={() => toggle(o.value)}
                    />
                    <span className="truncate">{o.value}</span>
                  </span>
                  <span className="shrink-0 rounded-full bg-muted px-1.5 text-[10px] text-muted-foreground">
                    {o.count.toLocaleString()}
                  </span>
                </label>
              );
            })
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}

/** Source/provider multi-select popover. Options come from /jobs/facets
 *  (one per registered adapter with rows in the current slice). Pattern
 *  mirrors CountryFilter — search input, Select-all / Clear, checkbox
 *  list with counts. ``source`` values are registered tokens
 *  (``linkedin``, ``jobspy_indeed``, ...) so we show them monospace to
 *  hint their identifier-ness. */
function SourceFilter({
  filters,
  options,
}: {
  filters: JobsFilters;
  options: { value: string; count: number }[];
}) {
  const [query, setQuery] = useState("");
  const selected = new Set(filters.source_in);
  const total = options.length;

  const merged = [
    ...options,
    ...filters.source_in
      .filter((c) => !options.some((o) => o.value === c))
      .map((value) => ({ value, count: 0 })),
  ];
  const filtered = query.trim()
    ? merged.filter((o) => o.value.toLowerCase().includes(query.trim().toLowerCase()))
    : merged;

  const label =
    filters.source_in.length === 0
      ? "Source"
      : filters.source_in.length === 1
        ? filters.source_in[0]
        : `${filters.source_in.length} sources`;

  const toggle = (v: string) => {
    const next = new Set(selected);
    if (next.has(v)) next.delete(v);
    else next.add(v);
    filters.setSourceIn([...next]);
  };

  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          className="inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-xs font-medium text-muted-foreground hover:bg-accent"
          aria-label="Filter by source"
        >
          {label}
          <ChevronDown className="size-3" />
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" sideOffset={4} className="w-[calc(100vw-2rem)] p-0 sm:w-64">
        <div className="border-b px-2 py-1.5">
          <div className="flex items-center gap-2">
            <Search className="size-3 text-muted-foreground" aria-hidden />
            <input
              type="text"
              placeholder="Search sources…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              className="flex-1 bg-transparent text-xs outline-none placeholder:text-muted-foreground"
            />
          </div>
        </div>
        <div className="flex items-center justify-between gap-2 border-b px-2 py-1 text-[11px] text-muted-foreground">
          <button
            type="button"
            className="hover:text-foreground"
            onClick={() => filters.setSourceIn(merged.map((o) => o.value))}
          >
            Select all {total ? `(${total})` : ""}
          </button>
          <button
            type="button"
            className="hover:text-foreground"
            onClick={() => filters.setSourceIn([])}
          >
            Clear
          </button>
        </div>
        <div className="max-h-64 overflow-y-auto p-1">
          {filtered.length === 0 ? (
            <div className="px-2 py-3 text-center text-[11px] text-muted-foreground">
              No matches
            </div>
          ) : (
            filtered.map((o) => {
              const active = selected.has(o.value);
              return (
                <label
                  key={o.value}
                  className="flex cursor-pointer items-center justify-between gap-2 rounded px-1.5 py-1 text-xs hover:bg-accent"
                >
                  <span className="flex items-center gap-2 truncate">
                    <input
                      type="checkbox"
                      className="accent-primary"
                      checked={active}
                      onChange={() => toggle(o.value)}
                    />
                    <span className="truncate font-mono">{o.value}</span>
                  </span>
                  <span className="shrink-0 rounded-full bg-muted px-1.5 text-[10px] text-muted-foreground">
                    {o.count.toLocaleString()}
                  </span>
                </label>
              );
            })
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}

/** Freshness-decay sort toggle. Flips the server ``sort`` token between the
 *  stored ``final_score`` and the computed ``final_score_adjusted`` (which
 *  layers a ≤+5-point, 30d-half-life bonus on top). Stored scores are not
 *  mutated — this is purely an ordering overlay so the user can peek at a
 *  "newer jobs nudged up" view without committing to it. Off by default so
 *  the triage feed stays deterministic across sessions. */
function FreshnessToggle({ filters }: { filters: JobsFilters }) {
  // Single source of truth: ``show_raw_scores``. Pressed = raw mode on
  // (Score badge displays `unified_score`, sort swapped to `-final_score`).
  // Released = adjusted mode (badge shows `final_score_adjusted`, sort
  // uses `-final_score_adjusted`). Tracking this as its own flag (rather
  // than inferring from `sort`) keeps the polarity stable when the user
  // sorts by a non-score column (company, date, etc.).
  const rawMode = filters.show_raw_scores;
  return (
    <Toggle
      size="sm"
      pressed={rawMode}
      onPressedChange={(p) => {
        filters.setShowRawScores(p);
        // Swap the score-column default sort so the column the user sees
        // keeps driving the order. If the current sort is a different
        // column (e.g. "company_title"), leave it alone — they chose it.
        if (
          filters.sort === "-final_score" ||
          filters.sort === "-final_score_adjusted"
        ) {
          filters.setSort(p ? "-final_score" : "-final_score_adjusted");
        }
      }}
      title="By default the Score column shows the freshness-adjusted value: raw stored score plus the posting-age bonus/penalty (0-14d → up to +5; 14-34d → down to −7; 34d+ → floor). Press to revert Score to the raw stored unified_score and sort by it."
      aria-label="Show raw scores (ignore freshness adjustment)"
      className="border border-border text-xs font-medium text-muted-foreground data-[state=on]:border-primary data-[state=on]:bg-primary data-[state=on]:text-primary-foreground"
    >
      Raw score
    </Toggle>
  );
}
