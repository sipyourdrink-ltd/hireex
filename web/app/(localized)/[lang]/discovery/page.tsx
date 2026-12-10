import { notFound } from "next/navigation";

import DiscoveryPage from "@/components/discovery";
import { isLocale } from "@/i18n";

export default async function LocalizedDiscovery({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <DiscoveryPage locale={lang} />;
}
