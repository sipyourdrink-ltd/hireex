"use client";

/* MT-874 — persisted tour state (zustand + localStorage).
 *
 * Tracks which page-tours the user finished + a global flag for the
 * first-time landing overlay. Persisted under
 * ``hireex-tour-state`` so a cleared browser cache resets onboarding
 * but a deploy bump does not.
 */

import { create } from "zustand";
import { persist } from "zustand/middleware";

interface TourStoreState {
  completedPages: string[];
  globalCompleted: boolean;
  markPageCompleted: (pageId: string) => void;
  markGlobalCompleted: () => void;
  resetAll: () => void;
}

export const useTourStore = create<TourStoreState>()(
  persist(
    (set) => ({
      completedPages: [],
      globalCompleted: false,
      markPageCompleted: (pageId) =>
        set((s) => ({
          completedPages: s.completedPages.includes(pageId)
            ? s.completedPages
            : [...s.completedPages, pageId],
        })),
      markGlobalCompleted: () => set({ globalCompleted: true }),
      resetAll: () => set({ completedPages: [], globalCompleted: false }),
    }),
    { name: "hireex-tour-state" },
  ),
);
