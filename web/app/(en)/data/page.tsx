import type { Metadata } from "next";

import { PrivacyPage } from "@/components/privacy";
import { t } from "@/i18n";
import laneCopy from "@/messages/lanes/account.json";

export const metadata: Metadata = {
  title: `${laneCopy.en["privacy.title"]} — ${t("en", "app.name")}`,
  description: laneCopy.en["privacy.lede"],
  alternates: {
    canonical: "/data",
    languages: { en: "/data", ru: "/ru/data", he: "/he/data" },
  },
};

export default function EnglishData() {
  return <PrivacyPage locale="en" />;
}
