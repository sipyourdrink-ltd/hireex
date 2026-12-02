import { Suspense } from "react";

import { OnboardingGate } from "@/app/[locale]/(main)/_components/onboarding-gate";
import { TriagePageClient } from "@/app/[locale]/(main)/_components/triage-page-client";
import { TriageSkeleton } from "@/components/skeletons/triage-skeleton";

// The client body calls `useSearchParams` via `useJobsFilters()`. Next.js
// static-export bailout requires a Suspense boundary around any
// `useSearchParams` consumer — without it, `pnpm build` fails with
// "missing-suspense-with-csr-bailout" on this route.
//
// T-R04: the triage entry point renders the Oat Milk DashboardShell
// (per HANDOFF.md §4) instead of the legacy JobsPageClient body.
// /applied, /skipped and other locked-action routes still use
// JobsPageClient directly so their lock-action behaviour stays intact.
//
// T-506 + MT-290: `OnboardingGate` wraps the triage body and redirects
// first-run visitors to the single-page `/onboarding`. Gate is
// client-side (`/settings/personalization` file-state read); the
// Suspense boundary above it preserves the same static-export
// contract as before.
//
// MT-346: swap the `null` fallback for `<TriageSkeleton />` so first paint
// on Slow 3G is the shell + shimmer, not a black screen. The skeleton
// ships in the route chunk; CLS = 0 because card / row heights match.
export default function TriagePage() {
  return (
    <Suspense fallback={<TriageSkeleton />}>
      <OnboardingGate>
        <TriagePageClient />
      </OnboardingGate>
    </Suspense>
  );
}
