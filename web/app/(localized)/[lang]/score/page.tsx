import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { ScorePage } from "@/components/stats";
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
    title: `${laneCopy[lang]["score.title"]} — ${t(lang, "app.name")}`,
    description: laneCopy[lang]["score.lede"],
    alternates: {
      canonical: `/${lang}/score`,
      languages: { en: "/score", ru: "/ru/score", he: "/he/score" },
    },
  };
}

export default async function LocalizedScorePage({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <ScorePage locale={lang} />;
}
