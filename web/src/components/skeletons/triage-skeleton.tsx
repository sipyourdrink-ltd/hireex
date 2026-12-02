/* MT-346 — first-paint skeleton for /triage.
 *
 * The route's Suspense boundary used to render `null`, leaving the user on
 * a black screen for 1-3 s on Slow 3G while the JS bundle hydrated and the
 * first /jobs query roundtripped. This skeleton ships in the same chunk
 * so first paint becomes the skeleton, not a blank page.
 *
 * Layout mirrors the live shell at the same breakpoints so CLS = 0 when
 * the real data lands:
 *   - top bar shimmer (matches AppHeader's 48px height)
 *   - eyebrow + greeting bar (matches NarrativeHeadline's text rhythm)
 *   - mobile (`<sm`): 5 stacked cards mirroring JobCardList
 *   - sm+: TableSkeleton with the triage column set
 *
 * The `shimmer` utility lives in globals.css and respects
 * `prefers-reduced-motion` (animation silenced via the existing rule).
 */
import { TableSkeleton } from "@/components/skeletons/table-skeleton";

const TRIAGE_COLUMNS = ["Score", "Title", "Company", "Location", "Mode"];

export function TriageSkeleton() {
  return (
    <div className="min-h-dvh bg-background">
      {/* Top-bar shimmer — mirrors AppHeader's 48px row + safe-area inset. */}
      <div className="flex h-12 items-center gap-3 border-b border-border bg-background px-4 sm:px-6">
        <div className="shimmer h-6 w-6 rounded-full" />
        <div className="shimmer h-3 w-28 rounded" />
        <div className="ml-auto flex items-center gap-2">
          <div className="shimmer size-11 rounded-md sm:size-8" />
          <div className="shimmer h-11 w-24 rounded-full sm:h-8 sm:w-32" />
        </div>
      </div>

      <div className="grid gap-4 p-4 sm:p-6">
        {/* Headline shimmer — eyebrow + greeting bar. Heights match
            NarrativeHeadline's actual rendering so the swap is invisible. */}
        <div className="grid gap-2">
          <div className="shimmer h-3 w-40 rounded" />
          <div className="shimmer h-9 w-3/4 rounded sm:h-12 sm:w-1/2" />
        </div>

        {/* Mobile card list — visible under sm; matches JobCardList rows. */}
        <ul role="list" aria-hidden className="flex flex-col gap-2 sm:hidden">
          {Array.from({ length: 5 }, (_, i) => (
            <li
              key={`triage-card-skeleton-${i}`}
              className="flex items-center gap-3 rounded-lg border bg-card p-3"
            >
              <div className="shimmer size-12 shrink-0 rounded-full" />
              <div className="flex min-w-0 flex-1 flex-col gap-1">
                <div className="shimmer h-4 w-3/4 rounded" />
                <div className="shimmer h-3 w-1/2 rounded" />
                <div className="mt-1 flex items-center gap-1.5">
                  <div className="shimmer h-4 w-12 rounded-full" />
                  <div className="shimmer h-4 w-16 rounded-full" />
                </div>
              </div>
              <div className="shimmer size-11 shrink-0 rounded-md" />
            </li>
          ))}
        </ul>

        {/* Desktop table skeleton — visible from sm+. */}
        <div className="hidden sm:block">
          <TableSkeleton columns={TRIAGE_COLUMNS} rowCount={8} />
        </div>
      </div>
    </div>
  );
}
