import type { Metadata } from "next";

import DiscoveryPage from "@/components/discovery";
import { t } from "@/i18n";
import laneCopy from "@/messages/lanes/discovery.json";

export const metadata: Metadata = {
  title: `${laneCopy.en["discovery.title"]} — ${t("en", "app.name")}`,
  description: laneCopy.en["discovery.lede"],
  alternates: {
    canonical: "/discovery",
    languages: { en: "/discovery", ru: "/ru/discovery", he: "/he/discovery" },
  },
};

export default function EnglishDiscovery() {
  return <DiscoveryPage locale="en" />;
}
