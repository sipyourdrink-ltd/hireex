import type { Metadata } from "next";

import { Suspense } from "react";

import { ApplicationsLoading, ApplicationsRoute } from "@/components/applications";
import { t } from "@/i18n";

export const metadata: Metadata = {
  title: `${t("en", "nav.applications")} — ${t("en", "app.name")}`,
  alternates: {
    canonical: "/applied",
    languages: { en: "/applied", ru: "/ru/applied", he: "/he/applied" },
  },
};

export default function EnglishAppliedAliasPage() {
  return (
    <Suspense fallback={<ApplicationsLoading locale="en" />}>
      <ApplicationsRoute locale="en" />
    </Suspense>
  );
}
