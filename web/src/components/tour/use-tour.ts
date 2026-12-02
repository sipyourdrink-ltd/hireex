"use client";

/* MT-874 — tour engine (zustand) + ``useTour`` hook.
 *
 * The engine store holds the active ``TourStep[]`` and current index;
 * the hook exposes ``startGlobalTour`` / ``startPageTour`` that
 * filter the shared ``TOUR_STEPS`` registry and auto-navigate to the
 * first step's page when needed.
 */

import { useCallback } from "react";

import { usePathname, useRouter } from "next/navigation";
import { create } from "zustand";

import { TOUR_STEPS } from "./tour-steps";
import type { TourPageId, TourStep } from "./tour-types";
import { useTourStore } from "./use-tour-store";

// ---------------------------------------------------------------------------
// Engine store (internal)
// ---------------------------------------------------------------------------

interface TourEngine {
  active: boolean;
  steps: TourStep[];
  index: number;
  completeFn: (() => void) | null;
  _start: (steps: TourStep[], onComplete?: () => void) => void;
  _setIndex: (i: number) => void;
  _stop: (completed: boolean) => void;
}

export const useTourEngine = create<TourEngine>((set, get) => ({
  active: false,
  steps: [],
  index: 0,
  completeFn: null,
  _start: (steps, onComplete) => {
    if (get().active) return;
    set({ active: true, steps, index: 0, completeFn: onComplete ?? null });
  },
  _setIndex: (i) => set({ index: i }),
  _stop: (completed) => {
    const { completeFn } = get();
    if (completed) completeFn?.();
    set({ active: false, steps: [], index: 0, completeFn: null });
  },
}));

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/** Resolve the target element with a short polling window so the tour
 *  can survive a route transition that has not yet rendered the
 *  selector. Returns ``null`` after ``timeoutMs`` so the caller can
 *  fall back to a centered overlay. */
export function waitForElement(
  selector: string,
  timeoutMs = 8000,
): Promise<Element | null> {
  return new Promise((resolve) => {
    if (typeof document === "undefined") return resolve(null);
    const found = document.querySelector(selector);
    if (found) return resolve(found);
    const start = Date.now();
    const tick = () => {
      const el = document.querySelector(selector);
      if (el) return resolve(el);
      if (Date.now() - start > timeoutMs) return resolve(null);
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
}

// ---------------------------------------------------------------------------
// Public hook
// ---------------------------------------------------------------------------

export function useTour() {
  const router = useRouter();
  const pathname = usePathname();
  const markPageCompleted = useTourStore((s) => s.markPageCompleted);

  const startTour = useCallback(
    (steps: TourStep[], onComplete?: () => void) => {
      if (steps.length === 0) return;
      const firstPage = steps[0].page;
      const go = () => useTourEngine.getState()._start(steps, onComplete);
      if (firstPage && firstPage !== pathname) {
        router.push(firstPage);
        // Give the route transition a beat before mounting the overlay
        // so ``waitForElement`` does not race the new tree's render.
        setTimeout(go, 800);
      } else {
        go();
      }
    },
    [router, pathname],
  );

  const startGlobalTour = useCallback(
    (onComplete?: () => void) => startTour(TOUR_STEPS, onComplete),
    [startTour],
  );

  const startPageTour = useCallback(
    (pageId: TourPageId) => {
      const steps = TOUR_STEPS.filter((s) => s.pageId === pageId);
      startTour(steps, () => markPageCompleted(pageId));
    },
    [startTour, markPageCompleted],
  );

  const isActive = useCallback(() => useTourEngine.getState().active, []);

  return { startGlobalTour, startPageTour, isActive };
}
