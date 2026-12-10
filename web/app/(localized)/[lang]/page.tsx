import { notFound } from "next/navigation";

import Home from "@/components/home";
import { isLocale } from "@/i18n";

export default async function LocalizedHome({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <Home locale={lang} />;
}
