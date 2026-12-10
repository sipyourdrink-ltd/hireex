import type { Metadata } from "next";

import NotificationsPage from "@/components/notifications";
import { t } from "@/i18n";
import laneCopy from "@/messages/lanes/account.json";

export const metadata: Metadata = {
  title: `${laneCopy.en["notifications.title"]} — ${t("en", "app.name")}`,
  description: laneCopy.en["notifications.lede"],
  alternates: {
    canonical: "/notifications",
    languages: { en: "/notifications", ru: "/ru/notifications", he: "/he/notifications" },
  },
};

export default function EnglishNotifications() {
  return <NotificationsPage locale="en" />;
}
