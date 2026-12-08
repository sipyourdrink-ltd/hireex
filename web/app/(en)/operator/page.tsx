import type { Metadata } from "next";

import OperatorPage from "@/components/operator";
import { t } from "@/i18n";
import laneCopy from "@/messages/lanes/operator.json";

export const metadata: Metadata = {
  title: `${laneCopy.en["operator.title"]} — ${t("en", "app.name")}`,
  description: laneCopy.en["operator.lede"],
  alternates: {
    canonical: "/operator",
    languages: { en: "/operator", ru: "/ru/operator", he: "/he/operator" },
  },
};

export default function EnglishOperatorPage() {
  return <OperatorPage locale="en" />;
}
