import type { Metadata } from "next";

import { IngestPage } from "@/components/stats";
import { t } from "@/i18n";
import laneCopy from "@/messages/lanes/stats.json";

export const metadata: Metadata = {
  title: `${laneCopy.en["ingest.title"]} — ${t("en", "app.name")}`,
  description: laneCopy.en["ingest.lede"],
  alternates: {
    canonical: "/ingest",
    languages: { en: "/ingest", ru: "/ru/ingest", he: "/he/ingest" },
  },
};

export default function EnglishIngestPage() {
  return <IngestPage locale="en" />;
}
