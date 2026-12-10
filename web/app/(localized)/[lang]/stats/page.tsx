import type { Metadata } from "next";
import { notFound } from "next/navigation";

import StatsPage from "@/components/stats";
import { isLocale, t } from "@/i18n";
import laneCopy from "@/messages/lanes/stats.json";

export async function generateMetadata({
  params,
}: {
  params: Promise<{ lang: string }>;
}): Promise<Metadata> {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return {
    title: `${laneCopy[lang]["stats.title"]} — ${t(lang, "app.name")}`,
    description: laneCopy[lang]["stats.lede"],
    alternates: {
      canonical: `/${lang}/stats`,
      languages: { en: "/stats", ru: "/ru/stats", he: "/he/stats" },
    },
  };
}

export default async function LocalizedStatsPage({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <StatsPage locale={lang} />;
}
