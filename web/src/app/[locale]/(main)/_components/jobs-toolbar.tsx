/* MT-801 — Lazy-user filter toolbar for /today (a.k.a. /triage).
 *
 * Four chips, no more:
 *   - Source (multi-select facet pill)
 *   - Work type (remote / hybrid / onsite / unknown — multi-select)
 *   - Posted-within (24h / 72h / week / any — single-select)
 *   - Score floor (≥60 / 70 / 80 / 90 — single-select, optional)
 *
 * Plus a density toggle on the right (compact / comfortable). The
 * density toggle disappears below md so the mobile flow keeps the card
 * deck regardless. A "Clear" pill appears once any filter is active.
 *
 * Voice and copy follow MT-290's calm-register rule (per brand-reframe
 * master.md §3.1) — strings come from
 * `useTranslations("app.triage_toolbar")`.
 *
 * The toolbar is presentational only: every read/write goes through
 * `useTriageFilters()` so the URL stays the single source of truth.
 */
"use client";

import { ChevronDown, RotateCcw, Rows3, LayoutList } from "lucide-react";
import { useTranslations } from "next-intl";
import * as React from "react";

import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import {
  POSTED_WITHIN_VALUES,
  SCORE_FLOOR_VALUES,
  TRIAGE_WORK_TYPES,
  type PostedWithin,
  type ScoreFloor,
  type TriageWorkType,
  type UseTriageFiltersReturn,
} from "@/hooks/use-triage-filters";
import { cn } from "@/lib/utils";

/** Compact / comfortable density on the operator path. ``compact`` is
 *  the denser tabular layout; ``comfortable`` keeps the existing card
 *  deck. The mobile toggle is hidden — mobile always renders the card
 *  deck per MT-290. */
export type TriageDensity = "compact" | "comfortable";

export interface JobsToolbarProps {
  filters: UseTriageFiltersReturn;
  density: TriageDensity;
  onDensityChange: (next: TriageDensity) => void;
  /** Source facet options pulled from `/jobs/facets`. Empty list hides
   *  the source chip until the backend has rows. */
  sourceOptions?: { value: string; count: number }[];
  /** Optional per-work-type counts for the work-type popover. */
  workTypeCounts?: Partial<Record<TriageWorkType, number>>;
  className?: string;
}

/** Public toolbar. Renders a single horizontal row of pill buttons,
 *  collapsing onto two rows below md. */
export function JobsToolbar({
  filters,
  density,
  onDensityChange,
  sourceOptions = [],
  workTypeCounts,
  className,
}: JobsToolbarProps): React.ReactElement {
  const t = useTranslations("app.triage_toolbar");
  return (
    <div
      role="toolbar"
      aria-label={t("aria_label")}
      className={cn(
        "flex w-full flex-wrap items-center gap-2",
        className,
      )}
    >
      <SourceChip
        filters={filters}
        options={sourceOptions}
        label={t("source")}
        emptyLabel={t("source")}
        clearLabel={t("clear")}
      />
      <WorkTypeChip
        filters={filters}
        counts={workTypeCounts}
        label={t("work_type")}
        labels={{
          remote: t("work_remote"),
          hybrid: t("work_hybrid"),
          onsite: t("work_onsite"),
          unknown: t("work_unknown"),
        }}
        clearLabel={t("clear")}
      />
      <PostedWithinChip
        filters={filters}
        label={t("posted_within")}
        labels={{
          any: t("posted_any"),
          "24h": t("posted_24h"),
          "72h": t("posted_72h"),
          week: t("posted_week"),
          "14d": t("posted_14d"),
          "30d": t("posted_30d"),
        }}
      />
      <ScoreFloorChip
        filters={filters}
        label={t("score_floor")}
        anyLabel={t("score_any")}
      />
      {filters.activeCount > 0 ? (
        <button
          type="button"
          onClick={filters.reset}
          aria-label={t("clear_all_aria")}
          className={cn(
            "inline-flex items-center gap-1.5 rounded-full border border-dashed",
            "border-border px-3 py-1 text-xs text-muted-foreground",
            "hover:bg-accent hover:text-foreground",
          )}
        >
          <RotateCcw className="size-3" aria-hidden="true" />
          {t("clear_count", { count: filters.activeCount })}
        </button>
      ) : null}
      <div className="ms-auto hidden md:flex">
        <DensityToggle
          density={density}
          onChange={onDensityChange}
          compactLabel={t("density_compact")}
          comfortableLabel={t("density_comfortable")}
          ariaLabel={t("density_aria")}
        />
      </div>
    </div>
  );
}

// -----------------------------------------------------------------------------
// Sub-components
// -----------------------------------------------------------------------------

function ChipButton({
  active,
  children,
  ...rest
}: React.ButtonHTMLAttributes<HTMLButtonElement> & { active?: boolean }) {
  return (
    <button
      type="button"
      {...rest}
      className={cn(
        "inline-flex items-center gap-1 rounded-full border px-3 py-1 text-xs font-medium",
        "transition-colors",
        active
          ? "border-primary bg-primary text-primary-foreground"
          : "border-border bg-background text-muted-foreground hover:bg-accent",
        rest.className,
      )}
    >
      {children}
    </button>
  );
}

function SourceChip({
  filters,
  options,
  label,
  emptyLabel,
  clearLabel,
}: {
  filters: UseTriageFiltersReturn;
  options: { value: string; count: number }[];
  label: string;
  emptyLabel: string;
  clearLabel: string;
}) {
  const selected = new Set(filters.source);
  const merged = [
    ...options,
    ...filters.source
      .filter((s) => !options.some((o) => o.value === s))
      .map((value) => ({ value, count: 0 })),
  ];
  const headerLabel =
    filters.source.length === 0
      ? emptyLabel
      : filters.source.length === 1
        ? filters.source[0]
        : `${label}: ${filters.source.length}`;

  const toggle = (v: string) => {
    const next = new Set(selected);
    if (next.has(v)) next.delete(v);
    else next.add(v);
    filters.setSource([...next]);
  };

  return (
    <Popover>
      <PopoverTrigger asChild>
        <ChipButton active={filters.source.length > 0}>
          {headerLabel}
          <ChevronDown className="size-3" aria-hidden="true" />
        </ChipButton>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        sideOffset={4}
        className="w-[calc(100vw-2rem)] p-0 sm:w-64"
      >
        <div className="max-h-64 overflow-y-auto p-1">
          {merged.length === 0 ? (
            <div className="px-2 py-3 text-center text-[11px] text-muted-foreground">
              {emptyLabel}
            </div>
          ) : (
            merged.map((o) => {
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
        {filters.source.length > 0 ? (
          <button
            type="button"
            className="block w-full border-t px-3 py-1.5 text-left text-xs text-muted-foreground hover:bg-accent"
            onClick={() => filters.setSource([])}
          >
            {clearLabel}
          </button>
        ) : null}
      </PopoverContent>
    </Popover>
  );
}

function WorkTypeChip({
  filters,
  counts,
  label,
  labels,
  clearLabel,
}: {
  filters: UseTriageFiltersReturn;
  counts?: Partial<Record<TriageWorkType, number>>;
  label: string;
  labels: Record<TriageWorkType, string>;
  clearLabel: string;
}) {
  const selected = new Set(filters.work_type);
  const headerLabel =
    filters.work_type.length === 0
      ? label
      : filters.work_type.length === 1
        ? labels[filters.work_type[0]]
        : `${label}: ${filters.work_type.length}`;

  const toggle = (v: TriageWorkType) => {
    const next = new Set(selected);
    if (next.has(v)) next.delete(v);
    else next.add(v);
    filters.setWorkType([...next]);
  };

  return (
    <Popover>
      <PopoverTrigger asChild>
        <ChipButton active={filters.work_type.length > 0}>
          {headerLabel}
          <ChevronDown className="size-3" aria-hidden="true" />
        </ChipButton>
      </PopoverTrigger>
      <PopoverContent align="start" sideOffset={4} className="w-56 p-1">
        <div className="grid gap-0.5">
          {TRIAGE_WORK_TYPES.map((wt) => {
            const active = selected.has(wt);
            const count = counts?.[wt];
            return (
              <label
                key={wt}
                className="flex cursor-pointer items-center justify-between gap-2 rounded px-1.5 py-1 text-xs hover:bg-accent"
              >
                <span className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    className="accent-primary"
                    checked={active}
                    onChange={() => toggle(wt)}
                  />
                  {labels[wt]}
                </span>
                {count != null ? (
                  <span className="rounded-full bg-muted px-1.5 text-[10px] text-muted-foreground">
                    {count}
                  </span>
                ) : null}
              </label>
            );
          })}
          {filters.work_type.length > 0 ? (
            <button
              type="button"
              className="mt-1 rounded px-1.5 py-1 text-left text-xs text-muted-foreground hover:bg-accent"
              onClick={() => filters.setWorkType([])}
            >
              {clearLabel}
            </button>
          ) : null}
        </div>
      </PopoverContent>
    </Popover>
  );
}

function PostedWithinChip({
  filters,
  label,
  labels,
}: {
  filters: UseTriageFiltersReturn;
  label: string;
  labels: Record<PostedWithin, string>;
}) {
  const headerLabel =
    filters.posted_within === "any" ? label : labels[filters.posted_within];
  return (
    <Popover>
      <PopoverTrigger asChild>
        <ChipButton active={filters.posted_within !== "any"}>
          {headerLabel}
          <ChevronDown className="size-3" aria-hidden="true" />
        </ChipButton>
      </PopoverTrigger>
      <PopoverContent align="start" sideOffset={4} className="w-44 p-1">
        <div role="listbox" className="grid gap-0.5">
          {POSTED_WITHIN_VALUES.map((v) => {
            const active = v === filters.posted_within;
            return (
              <button
                key={v}
                type="button"
                role="option"
                aria-selected={active}
                onClick={() => filters.setPostedWithin(v)}
                className={cn(
                  "rounded px-2 py-1 text-left text-xs",
                  active
                    ? "bg-primary text-primary-foreground"
                    : "text-muted-foreground hover:bg-accent",
                )}
              >
                {labels[v]}
              </button>
            );
          })}
        </div>
      </PopoverContent>
    </Popover>
  );
}

function ScoreFloorChip({
  filters,
  label,
  anyLabel,
}: {
  filters: UseTriageFiltersReturn;
  label: string;
  anyLabel: string;
}) {
  const headerLabel =
    filters.score_floor == null ? label : `${label}: ${filters.score_floor}+`;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <ChipButton active={filters.score_floor != null}>
          {headerLabel}
          <ChevronDown className="size-3" aria-hidden="true" />
        </ChipButton>
      </PopoverTrigger>
      <PopoverContent align="start" sideOffset={4} className="w-40 p-1">
        <div role="listbox" className="grid gap-0.5">
          <button
            type="button"
            role="option"
            aria-selected={filters.score_floor == null}
            onClick={() => filters.setScoreFloor(null)}
            className={cn(
              "rounded px-2 py-1 text-left text-xs",
              filters.score_floor == null
                ? "bg-primary text-primary-foreground"
                : "text-muted-foreground hover:bg-accent",
            )}
          >
            {anyLabel}
          </button>
          {SCORE_FLOOR_VALUES.map((v) => {
            const active = v === filters.score_floor;
            return (
              <button
                key={v}
                type="button"
                role="option"
                aria-selected={active}
                onClick={() => filters.setScoreFloor(v as ScoreFloor)}
                className={cn(
                  "rounded px-2 py-1 text-left text-xs tabular-nums",
                  active
                    ? "bg-primary text-primary-foreground"
                    : "text-muted-foreground hover:bg-accent",
                )}
              >
                {v}+
              </button>
            );
          })}
        </div>
      </PopoverContent>
    </Popover>
  );
}

function DensityToggle({
  density,
  onChange,
  compactLabel,
  comfortableLabel,
  ariaLabel,
}: {
  density: TriageDensity;
  onChange: (next: TriageDensity) => void;
  compactLabel: string;
  comfortableLabel: string;
  ariaLabel: string;
}) {
  return (
    <div
      role="group"
      aria-label={ariaLabel}
      className="inline-flex items-center gap-0.5 rounded-full border border-border bg-background p-0.5"
    >
      <button
        type="button"
        aria-pressed={density === "comfortable"}
        title={comfortableLabel}
        onClick={() => onChange("comfortable")}
        className={cn(
          "inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-medium",
          density === "comfortable"
            ? "bg-primary text-primary-foreground"
            : "text-muted-foreground hover:bg-accent",
        )}
      >
        <Rows3 className="size-3" aria-hidden="true" />
        <span className="sr-only sm:not-sr-only">{comfortableLabel}</span>
      </button>
      <button
        type="button"
        aria-pressed={density === "compact"}
        title={compactLabel}
        onClick={() => onChange("compact")}
        className={cn(
          "inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-medium",
          density === "compact"
            ? "bg-primary text-primary-foreground"
            : "text-muted-foreground hover:bg-accent",
        )}
      >
        <LayoutList className="size-3" aria-hidden="true" />
        <span className="sr-only sm:not-sr-only">{compactLabel}</span>
      </button>
    </div>
  );
}
