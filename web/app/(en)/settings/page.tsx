import type { Metadata } from "next";

import SettingsWorkbench from "@/components/settings-workbench";
import { t } from "@/i18n";

export const metadata: Metadata = {
  title: `${t("en", "settings.title")} — ${t("en", "app.name")}`,
  description: t("en", "settings.lede"),
  alternates: {
    canonical: "/settings",
    languages: { en: "/settings", ru: "/ru/settings", he: "/he/settings" },
  },
};

export default function EnglishSettings() {
  return <SettingsWorkbench locale="en" />;
}
