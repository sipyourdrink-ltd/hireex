import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { IngestPage } from "@/components/stats";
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
    title: `${laneCopy[lang]["ingest.title"]} — ${t(lang, "app.name")}`,
    description: laneCopy[lang]["ingest.lede"],
    alternates: {
      canonical: `/${lang}/ingest`,
      languages: { en: "/ingest", ru: "/ru/ingest", he: "/he/ingest" },
    },
  };
}

export default async function LocalizedIngestPage({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <IngestPage locale={lang} />;
}
