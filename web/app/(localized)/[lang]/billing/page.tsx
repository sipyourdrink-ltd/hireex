import { notFound } from "next/navigation";

import { BillingAccountPage } from "@/components/billing-account";
import { isLocale } from "@/i18n";

export default async function LocalizedBilling({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <BillingAccountPage locale={lang} />;
}
