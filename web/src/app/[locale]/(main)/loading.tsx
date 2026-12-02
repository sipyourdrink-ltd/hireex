/* MT-610 — main-shell route-change skeleton.
 *
 * Reuses `<PageSkeleton />` so /history, /account, /settings, /agent,
 * /onboarding etc. paint a shimmer instead of a 200-300 ms blank
 * flash while their queries settle. The triage page already wires
 * `<TriageSkeleton />` inside its own `<Suspense>` fallback, so this
 * loader is for every other main-shell route that previously had
 * none.
 */

import { PageSkeleton } from "@/components/skeletons/page-skeleton";

export default function MainLoading() {
  return <PageSkeleton />;
}
