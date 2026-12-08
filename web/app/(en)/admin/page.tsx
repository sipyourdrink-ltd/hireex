import type { Metadata } from "next";

import AdminPage from "@/components/admin";
import { t } from "@/i18n";
import laneCopy from "@/messages/lanes/admin.json";

export const metadata: Metadata = {
  title: `${laneCopy.en["admin.title"]} — ${t("en", "app.name")}`,
  description: laneCopy.en["admin.lede"],
  alternates: {
    canonical: "/admin",
    languages: { en: "/admin", ru: "/ru/admin", he: "/he/admin" },
  },
};

export default function EnglishAdminPage() {
  return <AdminPage locale="en" />;
}
