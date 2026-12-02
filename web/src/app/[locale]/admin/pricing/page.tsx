/* /admin/pricing — pricing config editor + live margin calculator (MT-44).
 *
 * Server component: fetches OR rack rates once (cached 5 min via Next.js
 * `revalidate` + tag bust — see MT-135). Passes prices + freshness
 * metadata down as props so client components can show "estimate paused"
 * during an OR outage instead of a misleading 100% margin.
 */
import { getTranslations } from "next-intl/server";

import { PricingClient } from "./_components/pricing-client";
import { fetchModelPrices } from "@/lib/openrouter";

// All OR model slugs used by any plan tier — kept here so the server
// fetch is bounded and explicit. Mirrors PLAN_MODELS in plan-edit-form.tsx.
//
// MT-77: OR slugs use a DOT (4.5, 4.6) — the previous list shipped
// dashes, which silently 404'd at OR's price endpoint and made every
// plan look 100% margin (no rack rate → margin = priceCents - 0). Also
// drops ``claude-sonnet-4-5`` which never existed on OR.
const ALL_MODEL_IDS = [
  "anthropic/claude-haiku-4.5",
  "anthropic/claude-sonnet-4.6",
];

export default async function AdminPricingPage() {
  const t = await getTranslations("admin.pricing");
  const { prices, lastFetchedAt, upstreamFailed } =
    await fetchModelPrices(ALL_MODEL_IDS);

  return (
    <div className="space-y-6">
      <header>
        <h2 className="text-lg font-semibold">{t("title")}</h2>
        <p className="text-sm text-muted-foreground">{t("subtitle")}</p>
      </header>
      <PricingClient
        prices={prices}
        lastFetchedAt={lastFetchedAt}
        upstreamFailed={upstreamFailed}
      />
    </div>
  );
}
