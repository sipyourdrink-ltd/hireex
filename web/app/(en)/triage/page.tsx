import type { Metadata } from "next";
import { Suspense } from "react";

import { JobsLoading } from "@/components/jobs-page";
import { TriageQueue } from "@/components/triage";
import { t } from "@/i18n";

export const metadata: Metadata = {
  title: `${t("en", "triage.title")} — ${t("en", "app.name")}`,
  alternates: {
    canonical: "/triage",
    languages: {
      en: "/triage",
      ru: "/ru/triage",
      he: "/he/triage",
    },
  },
};

export default function EnglishTriagePage() {
  return (
    <Suspense fallback={<JobsLoading locale="en" />}>
      <TriageQueue locale="en" pageSize={20} />
    </Suspense>
  );
}
