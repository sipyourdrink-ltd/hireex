/* MT-10 — Advanced / Flows.
 *
 * The Flows UI body is owned by MT-14 — for the MT-10 surface we ship a
 * read-only landing that points at the flows API, fenced behind Pro so
 * the eventual editor's anchor copy lands on a stable target.
 */
import { AdvancedFence } from "@/app/[locale]/(main)/advanced/_components/advanced-fence";

export default function AdvancedFlowsPage() {
  return (
    <AdvancedFence min="pro">
      <div className="flex flex-col gap-3">
        <h1 className="text-lg font-semibold">Flows</h1>
        <p className="max-w-prose text-sm text-muted-foreground">
          The graph editor is on the way (MT-14). Until it ships you can
          inspect the live flow definitions through the Prefect API and
          start one-off runs from the CLI; this page becomes the editor
          surface as soon as MT-14 lands.
        </p>
        <a
          href="/api/flows"
          className="text-sm underline underline-offset-2 hover:text-foreground"
        >
          Inspect /api/flows
        </a>
      </div>
    </AdvancedFence>
  );
}
