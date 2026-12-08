import { notFound } from "next/navigation";

import AgentDataPage from "@/components/agent-data";
import { isLocale } from "@/i18n";

export default async function LocalizedAgentData({
  params,
}: {
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return <AgentDataPage locale={lang} />;
}
