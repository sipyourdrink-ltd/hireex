/* MT-10 — Advanced / Queries.
 *
 * Thin wrapper around the legacy `/ingest` body (now an ingest ProcPage).
 * Queries editing is a Plus-tier capability, so the body is fenced with
 * `<AdvancedFence min="plus">` — Free users see the same controls but
 * cannot edit them, with a single inline UpgradeAnchor at the top.
 */
import { AdvancedFence } from "@/app/[locale]/(main)/advanced/_components/advanced-fence";
import { ProcPage } from "@/app/[locale]/(main)/_components/proc-page";

export default function AdvancedQueriesPage() {
  return (
    <AdvancedFence min="plus">
      <ProcPage name="ingest" />
    </AdvancedFence>
  );
}
