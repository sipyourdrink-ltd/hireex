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
      canonical: `/${lang}/applications`,
      languages: {
        en: "/applications",
        ru: "/ru/applications",
        he: "/he/applications",
      },
    },
  };
}

export default async function LocalizedApplicationsPage({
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
