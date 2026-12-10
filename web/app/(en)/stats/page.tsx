import type { Metadata } from "next";

import StatsPage from "@/components/stats";
import { t } from "@/i18n";
import laneCopy from "@/messages/lanes/stats.json";

export const metadata: Metadata = {
  title: `${laneCopy.en["stats.title"]} — ${t("en", "app.name")}`,
  description: laneCopy.en["stats.lede"],
  alternates: {
    canonical: "/stats",
    languages: { en: "/stats", ru: "/ru/stats", he: "/he/stats" },
  },
};

export default function EnglishStatsPage() {
  return <StatsPage locale="en" />;
}
