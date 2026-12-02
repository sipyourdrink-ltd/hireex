"use client";

import { Suspense } from "react";

import { StatsPageClient } from "@/app/[locale]/(main)/stats/stats-page-client";
import { NerdPackGate } from "@/components/upsell/nerd-pack-gate";

/**
 * /stats — first-class analytics surface for the BI storytelling arc
 * introduced in T-504. Hosts the seven Recharts panels (score
 * distribution, tier mix, funnel, conversion trend, hour heatmap, axis
 * distributions, cost trend) behind a single window selector.
 *
 * MT-51: gated behind the Nerd Pack entitlement (admins bypass).
 * Regular users see the upsell screen instead.
 */
export default function StatsPage() {
  return (
    <NerdPackGate surface="Stats">
      <Suspense fallback={null}>
        <StatsPageClient />
      </Suspense>
    </NerdPackGate>
  );
}
