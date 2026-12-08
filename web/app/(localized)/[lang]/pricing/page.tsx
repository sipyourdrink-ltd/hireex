import { notFound } from "next/navigation";

import { PricingPage } from "@/components/pricing";
import { isLocale } from "@/i18n";

export default async function LocalizedPricing({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <PricingPage locale={lang} />;
}
