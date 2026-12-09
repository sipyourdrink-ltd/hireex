import { notFound } from "next/navigation";

import NotificationsPage from "@/components/notifications";
import { isLocale } from "@/i18n";

export default async function LocalizedNotifications({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <NotificationsPage locale={lang} />;
}
