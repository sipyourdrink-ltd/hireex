/* /admin/pricing — subscription plan config editor (MT-44).
 *
 * Plans are optional subscriptions (Lemon Squeezy, off by default). LLM
 * usage is never resold: every model call runs on the user's own key,
 * so there is no model price or margin to show here.
 */
import { getTranslations } from "next-intl/server";

import { PricingClient } from "./_components/pricing-client";

export default async function AdminPricingPage() {
  const t = await getTranslations("admin.pricing");

  return (
    <div className="space-y-6">
      <header>
        <h2 className="text-lg font-semibold">{t("title")}</h2>
        <p className="text-sm text-muted-foreground">{t("subtitle")}</p>
      </header>
      <PricingClient />
    </div>
  );
}
