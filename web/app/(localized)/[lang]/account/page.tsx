import { notFound } from "next/navigation";

import { AccountPage } from "@/components/privacy";
import { isLocale } from "@/i18n";

export default async function LocalizedAccount({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <AccountPage locale={lang} />;
}
