import { notFound } from "next/navigation";

import { PrivacyPage } from "@/components/privacy";
import { isLocale } from "@/i18n";

export default async function LocalizedData({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <PrivacyPage locale={lang} />;
}
