import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { Suspense } from "react";

import { JobsLoading } from "@/components/jobs-page";
import { TriageQueue } from "@/components/triage";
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
    title: `${t(lang, "triage.title")} — ${t(lang, "app.name")}`,
    alternates: {
      canonical: `/${lang}/triage`,
      languages: {
        en: "/triage",
        ru: "/ru/triage",
        he: "/he/triage",
      },
    },
  };
}

export default async function LocalizedTriagePage({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return (
    <Suspense fallback={<JobsLoading locale={lang} />}>
      <TriageQueue locale={lang} pageSize={20} />
    </Suspense>
  );
}
