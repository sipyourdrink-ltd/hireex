import { notFound } from "next/navigation";

import Onboarding from "@/components/onboarding";
import { isLocale } from "@/i18n";

export default async function LocalizedOnboarding({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <Onboarding locale={lang} />;
}
