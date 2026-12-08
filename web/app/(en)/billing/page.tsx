import type { Metadata } from "next";

import { BillingAccountPage } from "@/components/billing-account";
import { t } from "@/i18n";
import laneCopy from "@/messages/lanes/billing.json";

export const metadata: Metadata = {
  title: `${laneCopy.en["billing.title"]} — ${t("en", "app.name")}`,
  description: laneCopy.en["billing.lede"],
  robots: { index: false, follow: false },
};

export default function EnglishBilling() {
  return <BillingAccountPage locale="en" />;
}
