import { notFound } from "next/navigation";

import About from "@/components/about";
import { isLocale } from "@/i18n";

export default async function LocalizedAbout({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <About locale={lang} />;
}
