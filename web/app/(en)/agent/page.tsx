import type { Metadata } from "next";

import AgentWorkbenchPage from "@/components/agent-workbench";
import { t } from "@/i18n";
import laneCopy from "@/messages/lanes/agent-workbench.json";

export const metadata: Metadata = {
  title: `${laneCopy.en["agentWorkbench.title"]} — ${t("en", "app.name")}`,
  description: laneCopy.en["agentWorkbench.lede"],
  alternates: {
    canonical: "/agent",
    languages: { en: "/agent", ru: "/ru/agent", he: "/he/agent" },
  },
};

export default function EnglishAgent() {
  return <AgentWorkbenchPage locale="en" />;
}
