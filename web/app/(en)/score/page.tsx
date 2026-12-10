import type { Metadata } from "next";

import { ScorePage } from "@/components/stats";
import { t } from "@/i18n";
import laneCopy from "@/messages/lanes/stats.json";

export const metadata: Metadata = {
  title: `${laneCopy.en["score.title"]} — ${t("en", "app.name")}`,
  description: laneCopy.en["score.lede"],
  alternates: {
    canonical: "/score",
    languages: { en: "/score", ru: "/ru/score", he: "/he/score" },
  },
};

export default function EnglishScorePage() {
  return <ScorePage locale="en" />;
}
