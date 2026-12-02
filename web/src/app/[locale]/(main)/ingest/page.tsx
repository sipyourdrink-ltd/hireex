"use client";

import { ProcPage } from "@/app/[locale]/(main)/_components/proc-page";
import { NerdPackGate } from "@/components/upsell/nerd-pack-gate";

export default function IngestPage() {
  return (
    <NerdPackGate surface="Ingest">
      <ProcPage name="ingest" />
    </NerdPackGate>
  );
}
