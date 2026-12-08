import type { Metadata } from "next";
import { notFound } from "next/navigation";

import AdminPage from "@/components/admin";
import { isLocale, t } from "@/i18n";
import laneCopy from "@/messages/lanes/admin.json";

export async function generateMetadata({
  params,
}: {
  params: Promise<{ lang: string }>;
}): Promise<Metadata> {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return {
    title: `${laneCopy[lang]["admin.title"]} — ${t(lang, "app.name")}`,
    description: laneCopy[lang]["admin.lede"],
    alternates: {
      canonical: `/${lang}/admin`,
      languages: { en: "/admin", ru: "/ru/admin", he: "/he/admin" },
    },
  };
}

export default async function LocalizedAdminPage({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <AdminPage locale={lang} />;
}
