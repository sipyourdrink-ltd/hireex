/* MT-610 — public-shell route-change skeleton.
 *
 * Marketing surfaces (/pricing, /landing, etc.) used to flash blank
 * during nav. A minimal shimmer aligned with the brand canvas keeps
 * the perceived performance closer to the static-export baseline.
 */

export default function PublicLoading() {
  return (
    <div className="mx-auto grid w-full max-w-3xl gap-4 px-4 py-12">
      <div className="shimmer h-8 w-3/4 rounded" />
      <div className="shimmer h-5 w-1/2 rounded" />
      <div className="shimmer mt-6 h-40 w-full rounded-lg" />
      <div className="shimmer h-40 w-full rounded-lg" />
    </div>
  );
}
