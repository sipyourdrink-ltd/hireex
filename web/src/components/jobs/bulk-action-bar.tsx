"use client";

import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Drawer,
  DrawerClose,
  DrawerContent,
  DrawerHeader,
  DrawerTitle,
} from "@/components/ui/drawer";
import type { JobAction } from "@/lib/api";

export interface BulkActionBarProps {
  selectedIds: number[];
  onApply: (action: JobAction) => void;
  onArchive: () => void;
  onRescore: () => void;
  onClear: () => void;
  disabled?: boolean;
}

// Action buttons render in this fixed order so the muscle memory matches the
// single-row keyboard shortcuts (a / s / n / i / o / r) plus archive / rescore.
const ACTION_BUTTONS: ReadonlyArray<{ label: string; action: JobAction }> = [
  { label: "Applied", action: "applied" },
  { label: "Skipped", action: "skipped" },
  { label: "Queue", action: "next" },
  { label: "Interview", action: "interview" },
  { label: "Offer", action: "offer" },
  { label: "Rejected", action: "rejected" },
];

/**
 * Sticky bulk-action bar that appears once one or more rows are selected.
 *
 * Desktop (≥sm): horizontal row of action buttons, identical to v1.
 * Mobile (<sm): a single "N selected" button that opens a bottom-sheet
 * with one full-width button per action. Every target is ≥44px tall so
 * tap accuracy holds.
 *
 * Mounts only when `selectedIds.length > 0` and slides up from below via a
 * one-shot `data-open` flip on the first client frame — the initial render
 * paints off-screen so the transition has somewhere to move from. Position
 * is fixed-bottom-center, max-width clamps the bar so it never spans the
 * full viewport on wide monitors.
 */
export function BulkActionBar({
  selectedIds,
  onApply,
  onArchive,
  onRescore,
  onClear,
  disabled = false,
}: BulkActionBarProps) {
  const count = selectedIds.length;
  // Two-phase mount: render at translate-y-full on the first paint so the
  // transition has a starting frame, then flip data-open=true to slide in.
  const [open, setOpen] = useState(false);
  const [sheetOpen, setSheetOpen] = useState(false);
  useEffect(() => {
    if (count === 0) {
      setOpen(false);
      setSheetOpen(false);
      return;
    }
    // rAF → next paint → transition kicks in. setTimeout(0) also works
    // but rAF is the idiomatic "after commit" cue in React.
    const id = requestAnimationFrame(() => setOpen(true));
    return () => cancelAnimationFrame(id);
  }, [count]);

  if (count === 0) return null;

  const label = `${count} selected`;

  // Helper so the sheet closes itself after dispatching the action — keeps
  // the user on the page with one tap rather than requiring a separate
  // "close" gesture.
  const run = (fn: () => void) => {
    fn();
    setSheetOpen(false);
  };

  return (
    <div
      // Fixed wrapper centers the card and keeps it above the table/drawer.
      // pointer-events-none on the wrapper so the empty gutter either side
      // of the card stays click-through to the underlying page.
      className="pointer-events-none fixed inset-x-0 bottom-4 z-40 mx-auto flex max-w-3xl justify-center px-4"
    >
      <div
        data-open={open}
        role="toolbar"
        aria-label={`Bulk actions for ${count} selected ${count === 1 ? "job" : "jobs"}`}
        className="pointer-events-auto flex w-full items-center gap-2 rounded-lg border bg-background/95 px-3 py-2 shadow-lg backdrop-blur transition-transform duration-200 ease-out translate-y-full data-[open=true]:translate-y-0 sm:flex-wrap"
      >
        {/* Mobile: single "N selected · Actions" button plus Clear.
            Desktop: inline row of buttons (original behaviour). */}
        <button
          type="button"
          onClick={() => setSheetOpen(true)}
          disabled={disabled}
          className="inline-flex min-h-11 flex-1 items-center justify-center gap-2 rounded-md border border-primary bg-primary px-3 text-sm font-medium text-primary-foreground disabled:opacity-50 sm:hidden"
        >
          <span className="tabular-nums">{label}</span>
          <span aria-hidden className="opacity-80">· Actions</span>
        </button>

        <div className="hidden flex-wrap items-center gap-2 sm:flex">
          <span className="mr-1 text-sm font-medium tabular-nums">{label}</span>
          <div className="flex flex-wrap items-center gap-1.5">
            {ACTION_BUTTONS.map(({ label: l, action }) => (
              <Button
                key={action}
                size="sm"
                variant="outline"
                disabled={disabled}
                onClick={() => onApply(action)}
              >
                {l}
              </Button>
            ))}
            <Button size="sm" variant="outline" disabled={disabled} onClick={onArchive}>
              Archive
            </Button>
            <Button size="sm" variant="default" disabled={disabled} onClick={onRescore}>
              Rescore
            </Button>
          </div>
        </div>

        <Button
          size="sm"
          variant="ghost"
          className="ml-auto min-h-11 sm:min-h-9"
          onClick={onClear}
        >
          Clear
        </Button>
      </div>

      {/* Mobile-only bottom sheet with the full action set. Renders on
          every viewport so the trigger button works identically whether
          Tailwind's media query is dormant or active, but the trigger is
          hidden under sm:hidden so desktop never sees it. */}
      <Drawer open={sheetOpen} onOpenChange={setSheetOpen}>
        <DrawerContent>
          <DrawerHeader>
            <DrawerTitle className="text-base">{label}</DrawerTitle>
          </DrawerHeader>
          <div className="grid grid-cols-2 gap-2 px-3 pb-4">
            {ACTION_BUTTONS.map(({ label: l, action }) => (
              <button
                key={action}
                type="button"
                disabled={disabled}
                onClick={() => run(() => onApply(action))}
                className="inline-flex min-h-12 items-center justify-center rounded-md border px-3 text-sm font-medium hover:bg-accent disabled:opacity-50"
              >
                {l}
              </button>
            ))}
            <button
              type="button"
              disabled={disabled}
              onClick={() => run(onArchive)}
              className="inline-flex min-h-12 items-center justify-center rounded-md border px-3 text-sm font-medium hover:bg-accent disabled:opacity-50"
            >
              Archive
            </button>
            <button
              type="button"
              disabled={disabled}
              onClick={() => run(onRescore)}
              className="col-span-2 inline-flex min-h-12 items-center justify-center rounded-md bg-primary px-3 text-sm font-medium text-primary-foreground disabled:opacity-50"
            >
              Rescore
            </button>
            <DrawerClose asChild>
              <Button variant="ghost" className="col-span-2 min-h-12">
                Cancel
              </Button>
            </DrawerClose>
          </div>
        </DrawerContent>
      </Drawer>
    </div>
  );
}
