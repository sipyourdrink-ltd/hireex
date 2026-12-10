import type { Metadata } from "next";
import { notFound } from "next/navigation";

import OperatorPage from "@/components/operator";
import { isLocale, t } from "@/i18n";
import laneCopy from "@/messages/lanes/operator.json";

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
    title: `${laneCopy[lang]["operator.title"]} — ${t(lang, "app.name")}`,
    description: laneCopy[lang]["operator.lede"],
    alternates: {
      canonical: `/${lang}/operator`,
      languages: { en: "/operator", ru: "/ru/operator", he: "/he/operator" },
    },
  };
}

export default async function LocalizedOperatorPage({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <OperatorPage locale={lang} />;
}
