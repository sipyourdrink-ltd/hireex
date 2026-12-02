/* MT-10 — Advanced / Scoring.
 *
 * Thin wrapper around the legacy `/score` body. Scoring weight authoring
 * is a Pro-tier capability — Plus users see the controls, can read the
 * current weights, but cannot move the sliders.
 */
import { AdvancedFence } from "@/app/[locale]/(main)/advanced/_components/advanced-fence";
import { ProcPage } from "@/app/[locale]/(main)/_components/proc-page";

export default function AdvancedScoringPage() {
  return (
    <AdvancedFence min="pro" scenario="disabled_field_plus_to_pro_weights">
      <ProcPage name="score" />
    </AdvancedFence>
  );
}
