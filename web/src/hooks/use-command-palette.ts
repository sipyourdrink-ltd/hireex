/* Command-palette state store.
 *
 * Two concerns live here:
 *
 * 1. Global UI chrome state — palette open/close, recent action history, and
 *    the "shortcuts help" dialog (a cross-cutting surface the palette needs
 *    to be able to open from any route).
 * 2. A bridge for the /jobs page to publish its current selection + a bundle
 *    of page-scoped callbacks (mark-selection, clear-filters, toggle-remote,
 *    toggle-include-archived, focus-search). The palette renders those
 *    actions disabled until the bridge is populated; navigation / proc
 *    controls / copy-URL stay usable everywhere. */
"use client";

import { create } from "zustand";

import type { JobAction } from "@/lib/api";

/** Action identifier passed through the "mark selection" bridge. The palette
 *  uses a string instead of a discriminated union so the handler on the Jobs
 *  page can fan out to either ``bulkMarkAction`` or ``bulkArchive``. */
export type BulkMarkTarget = JobAction | "archived";

export type PaletteAction = {
  id: string;
  label: string;
  group: string;
  shortcut?: string;
  keywords?: readonly string[];
  disabled?: boolean;
  run: () => void;
};

/** Page-scoped callbacks supplied by /jobs to back the workflow actions. Each
 *  is optional — the palette renders the associated item disabled when a
 *  callback is missing. */
export interface JobsContextBridge {
  /** Fire a bulk mark (or archive) for the currently selected rows. */
  markSelection: (target: BulkMarkTarget) => void;
  /** Reset every filter back to defaults. */
  clearFilters: () => void;
  /** Flip ``remote_only`` in the filter hook. */
  toggleRemoteOnly: () => void;
  /** Flip ``is_archived`` between null/true/false. The palette only toggles
   *  between "hide" (null) and "show" (true) — distinct from the Archived
   *  route (which pins it). */
  toggleIncludeArchived: () => void;
  /** Focus the free-text search input in the jobs toolbar. */
  focusSearch: () => void;
}

interface CommandPaletteState {
  open: boolean;
  recent: string[];
  selectedIds: number[];
  rescoreSelected: ((ids: number[]) => void) | null;
  jobsContext: JobsContextBridge | null;
  shortcutsHelpOpen: boolean;
  setOpen: (open: boolean) => void;
  toggle: () => void;
  pushRecent: (id: string) => void;
  setSelection: (ids: number[], rescore: (ids: number[]) => void) => void;
  clearSelection: () => void;
  setJobsContext: (ctx: JobsContextBridge | null) => void;
  setShortcutsHelpOpen: (open: boolean) => void;
  openShortcutsHelp: () => void;
}

export const useCommandPalette = create<CommandPaletteState>((set, get) => ({
  open: false,
  recent: [],
  selectedIds: [],
  rescoreSelected: null,
  jobsContext: null,
  shortcutsHelpOpen: false,
  setOpen: (open) => set({ open }),
  toggle: () => set({ open: !get().open }),
  pushRecent: (id) =>
    set((s) => ({
      recent: [id, ...s.recent.filter((x) => x !== id)].slice(0, 5),
    })),
  setSelection: (ids, rescore) =>
    set({ selectedIds: ids, rescoreSelected: rescore }),
  clearSelection: () => set({ selectedIds: [], rescoreSelected: null }),
  setJobsContext: (ctx) => set({ jobsContext: ctx }),
  setShortcutsHelpOpen: (open) => set({ shortcutsHelpOpen: open }),
  openShortcutsHelp: () => set({ shortcutsHelpOpen: true }),
}));
