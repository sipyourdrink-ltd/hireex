import { notFound } from "next/navigation";

import SettingsWorkbench from "@/components/settings-workbench";
import { isLocale } from "@/i18n";

export default async function LocalizedSettings({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <SettingsWorkbench locale={lang} />;
}
