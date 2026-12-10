import type { Metadata } from "next";
import { Suspense } from "react";

import JobsPage, { JobsLoading } from "@/components/jobs-page";
import { t } from "@/i18n";

export const metadata: Metadata = {
  title: `${t("en", "nav.jobs")} — ${t("en", "app.name")}`,
  alternates: {
    canonical: "/jobs",
    languages: {
      en: "/jobs",
      ru: "/ru/jobs",
      he: "/he/jobs",
    },
  },
};

export default function EnglishJobsPage() {
  return (
    <Suspense fallback={<JobsLoading locale="en" />}>
      <JobsPage locale="en" />
    </Suspense>
  );
}
