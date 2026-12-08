import type { Metadata } from "next";

import Onboarding from "@/components/onboarding";
import { t } from "@/i18n";

export const metadata: Metadata = {
  title: `${t("en", "onboarding.title")} — ${t("en", "app.name")}`,
  description: t("en", "onboarding.lede"),
  alternates: {
    canonical: "/onboarding",
    languages: { en: "/onboarding", ru: "/ru/onboarding", he: "/he/onboarding" },
  },
};

export default function EnglishOnboarding() {
  return <Onboarding locale="en" />;
}
