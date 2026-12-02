"use client";

/* MT-874 — onboarding tour shell.
 *
 * Mounts once in the app shell. Reads the tour engine state and
 * forwards step transitions to the ``TourOverlay`` portal. Active
 * lifecycle is fully zustand-driven; the engine itself is started
 * by callers via ``useTour().startGlobalTour()`` /
 * ``startPageTour()``. Auto-trigger on first paint is intentionally
 * NOT wired in MVP — the operator gates that on the per-user
 * ``onboarding_completed`` flag (future ticket).
 */

import { useCallback } from "react";

import { usePathname, useRouter } from "next/navigation";

import "./tour-theme.css";
import { TourOverlay } from "./tour-overlay";
import { useTourEngine, waitForElement } from "./use-tour";

export function OnboardingTour() {
  const router = useRouter();
  const pathname = usePathname();
  const active = useTourEngine((s) => s.active);
  const steps = useTourEngine((s) => s.steps);
  const index = useTourEngine((s) => s.index);
  const setIndex = useTourEngine((s) => s._setIndex);
  const stop = useTourEngine((s) => s._stop);

  const step = steps[index];

  const handleNext = useCallback(async () => {
    if (index >= steps.length - 1) {
      stop(true);
      return;
    }
    const next = steps[index + 1];
    if (next.page && next.page !== pathname && !next.isOverlay) {
      router.push(next.page);
      await new Promise((r) => setTimeout(r, 200));
      await waitForElement(next.selector);
    }
    setIndex(index + 1);
  }, [index, steps, pathname, router, setIndex, stop]);

  const handlePrev = useCallback(async () => {
    if (index <= 0) return;
    const prev = steps[index - 1];
    if (prev.page && prev.page !== pathname && !prev.isOverlay) {
      router.push(prev.page);
      await new Promise((r) => setTimeout(r, 200));
      await waitForElement(prev.selector);
    }
    setIndex(index - 1);
  }, [index, steps, pathname, router, setIndex]);

  const handleClose = useCallback(() => stop(false), [stop]);

  if (!active || !step) return null;

  return (
    <TourOverlay
      key={step.id}
      step={step}
      index={index}
      total={steps.length}
      onNext={handleNext}
      onPrev={handlePrev}
      onClose={handleClose}
    />
  );
}
