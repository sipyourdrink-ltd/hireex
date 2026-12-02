"use client";

/**
 * JobCardList — mobile-first stacked card rendering of the jobs table.
 *
 * Under ``<sm`` the 15-column DataTable is unusable (forces horizontal
 * scroll on 375px). This component renders the same ``Job[]`` as a list
 * of cards, one row per card:
 *   • leading TierRing (48px)
 *   • role_title (h3, struck-through when acted on)
 *   • "company · location" eyebrow
 *   • chips row: score band · source · work_type
 *   • trailing "⋯" action menu mirroring the table's context menu
 *
 * The card remains keyboard / tap accessible. Tapping anywhere outside
 * the action button opens the drawer; tapping ⋯ opens a bottom-sheet
 * menu with the same action set the desktop context menu surfaces.
 */

import { MoreHorizontal } from "lucide-react";
import { useState } from "react";

import { TierRing } from "@/components/hireex/tier-ring";
import { UserActionBadge } from "@/components/jobs/user-action-badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Drawer,
  DrawerClose,
  DrawerContent,
  DrawerDescription,
  DrawerHeader,
  DrawerTitle,
} from "@/components/ui/drawer";
import type { Job } from "@/lib/api";
import { cn } from "@/lib/utils";

export interface JobCardAction {
  label: string;
  onClick: () => void;
  /** When true, renders with destructive tone. */
  destructive?: boolean;
}

interface JobCardListProps {
  jobs: Job[];
  onOpen: (job: Job) => void;
  /** Returns the action list for a given row. Called on demand when the
   *  user opens the ⋯ menu, so stale closures can't fire. */
  actions: (job: Job) => JobCardAction[];
  /** Optional selection state for bulk flows. When provided, each card
   *  shows a ≥44px checkbox. */
  selectedIds?: number[];
  onToggleSelect?: (id: number) => void;
}

export function JobCardList({
  jobs,
  onOpen,
  actions,
  selectedIds,
  onToggleSelect,
}: JobCardListProps) {
  if (jobs.length === 0) return null;
  const selected = new Set(selectedIds ?? []);
  return (
    <ul role="list" className="flex flex-col gap-2">
      {jobs.map((job) => (
        <JobCard
          key={job.id}
          job={job}
          onOpen={() => onOpen(job)}
          actions={() => actions(job)}
          selected={selected.has(job.id)}
          onToggleSelect={onToggleSelect ? () => onToggleSelect(job.id) : undefined}
        />
      ))}
    </ul>
  );
}

function JobCard({
  job,
  onOpen,
  actions,
  selected,
  onToggleSelect,
}: {
  job: Job;
  onOpen: () => void;
  actions: () => JobCardAction[];
  selected?: boolean;
  onToggleSelect?: () => void;
}) {
  const [menuOpen, setMenuOpen] = useState(false);
  const isActedOn = Boolean(job.user_action) && job.user_action !== "next";
  // Drawer reads stale snapshots of the handler; rebuild every open.
  const actionList = menuOpen ? actions() : [];

  return (
    <li
      className={cn(
        "relative flex items-center gap-3 rounded-lg border bg-card p-3 transition-colors",
        "active:bg-accent/40",
        isActedOn && "border-l-4 border-l-muted-foreground/40",
      )}
    >
      {onToggleSelect && (
        <label
          // MT-342: 44px tap target (Apple HIG). Visual affordance is the
          // 24px Checkbox primitive — the native 16px input was invisible
          // against the dark card background and didn't read as tappable
          // on iOS Safari / Android Chrome.
          className="-my-2 flex size-11 shrink-0 items-center justify-center rounded-md"
          onClick={(e) => e.stopPropagation()}
          aria-label={`Select ${job.role_title}`}
        >
          <Checkbox
            checked={selected ?? false}
            // Drop the boolean arg — the parent's toggle is a pure flip,
            // it doesn't need the new value (it derives state from
            // `selectedIds`). Keeps the existing JobCard contract intact.
            onCheckedChange={() => onToggleSelect()}
            // 24px is the WCAG 2.5.5 minimum visual; the 44px hit area
            // lives on the wrapping label so HIG still passes.
            className="size-6"
          />
        </label>
      )}

      <button
        type="button"
        className="flex flex-1 items-center gap-3 text-left outline-none"
        onClick={onOpen}
        aria-label={`Open ${job.role_title} at ${job.company_title}`}
      >
        <TierRing score={job.match_score ?? job.final_score ?? 0} size={48} hideLabel />
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <h3
            className={cn(
              "truncate text-sm font-semibold leading-tight text-foreground",
              isActedOn && "line-through",
            )}
          >
            {job.role_title}
          </h3>
          <p className="truncate font-mono text-[10px] uppercase tracking-[0.12em] text-muted-foreground">
            {job.company_title}
            {job.role_location ? ` · ${job.role_location}` : ""}
          </p>
          <div className="mt-1 flex flex-wrap items-center gap-1.5">
            {job.work_type && (
              <span className="rounded-full border border-border bg-muted/40 px-1.5 py-0.5 text-[10px] text-muted-foreground">
                {job.work_type}
              </span>
            )}
            {job.source && (
              <span className="rounded-full border border-border bg-muted/40 px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                {job.source}
              </span>
            )}
            <UserActionBadge action={job.user_action} />
          </div>
        </div>
      </button>

      <button
        type="button"
        aria-label="Row actions"
        onClick={(e) => {
          e.stopPropagation();
          setMenuOpen(true);
        }}
        className="flex size-11 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground"
      >
        <MoreHorizontal className="size-5" />
      </button>

      <Drawer open={menuOpen} onOpenChange={setMenuOpen}>
        <DrawerContent>
          <DrawerHeader>
            <DrawerTitle className="text-base">{job.role_title}</DrawerTitle>
            <DrawerDescription>
              {job.company_title}
              {job.role_location ? ` · ${job.role_location}` : ""}
            </DrawerDescription>
          </DrawerHeader>
          <ActionSheet actions={actionList} onDone={() => setMenuOpen(false)} />
        </DrawerContent>
      </Drawer>
    </li>
  );
}

function ActionSheet({
  actions,
  onDone,
}: {
  actions: JobCardAction[];
  onDone: () => void;
}) {
  return (
    <div className="flex flex-col gap-1 px-2 pb-4">
      {actions.map((a) => (
        <button
          key={a.label}
          type="button"
          onClick={() => {
            a.onClick();
            onDone();
          }}
          className={cn(
            "flex min-h-11 w-full items-center rounded-md px-3 py-2 text-left text-sm font-medium",
            a.destructive
              ? "text-destructive hover:bg-destructive/10"
              : "text-foreground hover:bg-accent",
          )}
        >
          {a.label}
        </button>
      ))}
      <DrawerClose asChild>
        <Button variant="ghost" className="mt-1 min-h-11">
          Cancel
        </Button>
      </DrawerClose>
    </div>
  );
}

// Re-export so callers can unit-test without importing Job again.
export type { Job } from "@/lib/api";
