import type { Metadata } from "next";

import AgentDataPage from "@/components/agent-data";
import { t } from "@/i18n";
import laneCopy from "@/messages/lanes/agent-data.json";

export const metadata: Metadata = {
  title: `${laneCopy.en["agent.title"]} — ${t("en", "app.name")}`,
  description: laneCopy.en["agent.lede"],
  alternates: {
    canonical: "/agent",
    languages: { en: "/agent", ru: "/ru/agent", he: "/he/agent" },
  },
};

export default function EnglishAgentData() {
  return <AgentDataPage locale="en" />;
}
