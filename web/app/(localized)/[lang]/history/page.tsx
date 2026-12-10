import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { Suspense } from "react";

import { ApplicationsLoading, ApplicationsRoute } from "@/components/applications";
import { isLocale, t } from "@/i18n";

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
    title: `${t(lang, "nav.applications")} — ${t(lang, "app.name")}`,
    alternates: {
      canonical: `/${lang}/history`,
      languages: { en: "/history", ru: "/ru/history", he: "/he/history" },
    },
  };
}

export default async function LocalizedHistoryPage({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return (
    <Suspense fallback={<ApplicationsLoading locale={lang} />}>
      <ApplicationsRoute locale={lang} />
    </Suspense>
  );
}
