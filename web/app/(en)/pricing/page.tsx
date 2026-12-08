import type { Metadata } from "next";

import { PricingPage } from "@/components/pricing";
import { t } from "@/i18n";
import laneCopy from "@/messages/lanes/billing.json";

export const metadata: Metadata = {
  title: `${laneCopy.en["pricing.title"]} — ${t("en", "app.name")}`,
  description: laneCopy.en["pricing.lede"],
  alternates: {
    canonical: "/pricing",
    languages: { en: "/pricing", ru: "/ru/pricing", he: "/he/pricing" },
  },
};

export default function EnglishPricing() {
  return <PricingPage locale="en" />;
}
