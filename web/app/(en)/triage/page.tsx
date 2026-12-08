import type { Metadata } from "next";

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
  return <TriageQueue locale="en" pageSize={20} />;
}
