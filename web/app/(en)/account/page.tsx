import type { Metadata } from "next";

import { AccountPage } from "@/components/privacy";
import { t } from "@/i18n";
import laneCopy from "@/messages/lanes/account.json";

export const metadata: Metadata = {
  title: `${laneCopy.en["accountPage.title"]} — ${t("en", "app.name")}`,
  description: laneCopy.en["accountPage.lede"],
  alternates: {
    canonical: "/account",
    languages: { en: "/account", ru: "/ru/account", he: "/he/account" },
  },
};

export default function EnglishAccount() {
  return <AccountPage locale="en" />;
}
