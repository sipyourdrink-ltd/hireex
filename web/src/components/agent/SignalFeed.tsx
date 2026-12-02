/* Filterable feed for `agent_signals` rows.
 *
 *  Truncates `raw_text` to 200 chars and surfaces resolution outcome
 *  derived from `entity_mentions`:
 *  - 0 mentions  → no entity (muted)
 *  - 1 mention   → linked (default badge)
 *  - 2+ mentions → ambiguous (warning) */
"use client";

import { CircleDashed, Link2, MessageCircleQuestion } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import type { SignalDTO } from "@/lib/agent/types";

const MAX_TEXT = 200;

function classifyResolution(
  s: SignalDTO,
): { label: string; tone: "linked" | "ambiguous" | "none"; icon: React.ReactNode } {
  const mentions = s.entity_mentions?.length ?? 0;
  if (mentions === 0) {
    return {
      label: "No entity",
      tone: "none",
      icon: <CircleDashed className="size-3" />,
    };
  }
  if (mentions === 1) {
    return {
      label: "Linked",
      tone: "linked",
      icon: <Link2 className="size-3" />,
    };
  }
  return {
    label: "Ambiguous",
    tone: "ambiguous",
    icon: <MessageCircleQuestion className="size-3" />,
  };
}

function truncate(text: string, n = MAX_TEXT): string {
  if (text.length <= n) return text;
  return text.slice(0, n - 1) + "…";
}

function formatTs(ts: string | null | undefined): string {
  if (!ts) return "—";
  try {
    return new Date(ts).toLocaleString();
  } catch {
    return ts;
  }
}

export interface SignalFeedProps {
  signals: SignalDTO[];
}

export function SignalFeed({ signals }: SignalFeedProps) {
  if (signals.length === 0) {
    return (
      <div className="rounded-md border border-dashed border-border p-6 text-center text-sm text-muted-foreground">
        No signals match this filter.
      </div>
    );
  }
  return (
    <ul className="grid gap-2">
      {signals.map((s, idx) => {
        const res = classifyResolution(s);
        return (
          <li
            key={s.uuid ?? s.id ?? `${s.source_channel}-${idx}`}
            className="rounded-md border border-border bg-card px-3 py-2"
          >
            <div className="flex flex-wrap items-center gap-2 text-[11px]">
              <Badge variant="outline" className="font-mono uppercase">
                {s.source_channel}
              </Badge>
              <Badge
                variant={
                  res.tone === "linked"
                    ? "default"
                    : res.tone === "ambiguous"
                      ? "secondary"
                      : "outline"
                }
                className="gap-1"
              >
                {res.icon}
                {res.label}
              </Badge>
              <span className="text-muted-foreground">
                strength {s.signal_strength.toFixed(2)}
              </span>
              <span className="ml-auto text-muted-foreground">
                {formatTs(s.observed_ts)}
              </span>
            </div>
            <p className="mt-1 text-sm leading-snug text-foreground">
              {truncate(s.raw_text)}
            </p>
            {s.url && (
              <a
                href={s.url}
                target="_blank"
                rel="noreferrer noopener"
                className="mt-1 inline-block text-[11px] text-muted-foreground hover:text-foreground"
              >
                {s.url}
              </a>
            )}
          </li>
        );
      })}
    </ul>
  );
}
