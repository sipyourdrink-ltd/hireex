import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { Suspense } from "react";

import JobsPage, { JobsLoading } from "@/components/jobs-page";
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
    title: `${t(lang, "nav.jobs")} — ${t(lang, "app.name")}`,
    alternates: {
      canonical: `/${lang}/jobs`,
      languages: {
        en: "/jobs",
        ru: "/ru/jobs",
        he: "/he/jobs",
      },
    },
  };
}

export default async function LocalizedJobsPage({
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
      <JobsPage locale={lang} />
    </Suspense>
  );
}
