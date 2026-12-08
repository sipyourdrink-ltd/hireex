import { notFound } from "next/navigation";

import AgentWorkbenchPage from "@/components/agent-workbench";
import { isLocale } from "@/i18n";

export default async function LocalizedAgent({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <AgentWorkbenchPage locale={lang} />;
}
