/* MT-10 — Advanced / Sources.
 *
 * Thin wrapper around the legacy `/ingest` body. Source selection is a
 * Plus-tier capability — Free users see the same surface read-only.
 */
import { AdvancedFence } from "@/app/[locale]/(main)/advanced/_components/advanced-fence";
import { ProcPage } from "@/app/[locale]/(main)/_components/proc-page";

export default function AdvancedSourcesPage() {
  return (
    <AdvancedFence min="plus">
      <ProcPage name="ingest" />
    </AdvancedFence>
  );
}
