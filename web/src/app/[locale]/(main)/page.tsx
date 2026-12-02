/* MT-962 — Signed-in home: marketing-grade agent visualizer + CTA.
 *
 * Replaces the legacy MT-32 root redirect (`/` → `/triage`). The redirect
 * was a placeholder for bookmarks/Cloudflare healthchecks; it now serves
 * a real page so app.example.com/ delivers the same "wow-fishka" the
 * landing has, plus a one-tap CTA back into the operator surface
 * (`/triage`). Health probes still get a 200 OK.
 *
 * Marketing variant of `<AgentRunVisualizer />` from MT-954: always
 * cycling (no premium-truth fallback) — `staleMinutes={0}` short-
 * circuits the 24 h honesty gate so the surface always feels alive on
 * first paint, mirroring the public landing's contract. */
"use client";

import Link from "next/link";
import { useLocale } from "next-intl";

import { AgentRunVisualizer } from "@/components/agent/AgentRunVisualizer";

export default function RootPage(): React.ReactElement {
  const locale = useLocale();
  const isRu = locale === "ru";
  return (
    <div className="mx-auto grid w-full max-w-3xl gap-5 px-4 py-10">
      <AgentRunVisualizer staleMinutes={0} />
      <div className="grid gap-2">
        <p className="text-[14px] text-[color:var(--color-ink-65)]">
          {isRu
            ? "Ваша команда агентов уже в работе."
            : "Your team of agents is already at work."}
        </p>
        <Link
          href="/triage"
          className="font-mono text-[11px] uppercase tracking-[0.16em] text-[color:var(--color-ink)] underline-offset-4 hover:underline"
        >
          {isRu ? "Открыть очередь →" : "Open triage →"}
        </Link>
      </div>
    </div>
  );
}
