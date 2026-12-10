import { notFound } from "next/navigation";
import { Suspense } from "react";

import {
  ApplicationsLoading,
  ApplicationsRoute,
} from "@/components/applications";
import { isLocale } from "@/i18n";

const ALIAS_STATUSES = ["applied", "skipped", "rejected", "archived"] as const;
const LOCALES = ["ru", "he"] as const;

export const dynamicParams = false;

export function generateStaticParams() {
  return LOCALES.flatMap((lang) =>
    ALIAS_STATUSES.map((status) => ({ lang, status })),
  );
}

export default async function LocalizedStatusPage({
  params,
}: {
  params: Promise<{ lang: string; status: string }>;
}) {
  const { lang, status } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  if (!(ALIAS_STATUSES as readonly string[]).includes(status)) {
    notFound();
  }
  return (
    <Suspense fallback={<ApplicationsLoading locale={lang} />}>
      <ApplicationsRoute locale={lang} />
    </Suspense>
  );
}
