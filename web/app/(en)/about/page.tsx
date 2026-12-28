import type { Metadata } from "next";

import About from "@/components/about";
import { t } from "@/i18n";
import laneCopy from "@/messages/lanes/about.json";

export const metadata: Metadata = {
  title: `${laneCopy.en.title} — ${t("en", "app.name")}`,
  alternates: {
    canonical: "/about",
    languages: { en: "/about", ru: "/ru/about", he: "/he/about" },
  },
};

export default function EnglishAbout() {
  return <About locale="en" />;
}
