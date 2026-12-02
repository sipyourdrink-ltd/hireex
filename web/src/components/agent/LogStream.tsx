/* Live SSE log viewer.
 *
 *  Auto-scrolls to bottom unless the operator has scrolled away from
 *  the tail; once they scroll up the auto-follow turns off until they
 *  scroll back to the bottom (a UX classic — same pattern as
 *  `ui/log-viewer.tsx` for the procs page).
 *
 *  Mobile: the scroll area is capped at 50vh under sm and 60vh under
 *  md so the log strip doesn't swallow the entire viewport. Font drops
 *  to text-[10px]/leading-tight under xs, text-[11px]/leading-snug at
 *  ≥sm, matching the density-vs-legibility tradeoff called out in the
 *  spec. */
"use client";

import { Eraser, Radio, RefreshCcw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { useBreakpoint } from "@/hooks/use-media-query";
import { cn } from "@/lib/utils";
import type { AgentLogEvent } from "@/lib/agent/types";

function formatTs(ts: string | null | undefined): string {
  if (!ts) return "";
  try {
    return new Date(ts).toLocaleTimeString();
  } catch {
    return ts;
  }
}

function previewRefs(refs: Record<string, unknown> | undefined): string {
  if (!refs || Object.keys(refs).length === 0) return "";
  try {
    return JSON.stringify(refs);
  } catch {
    return "";
  }
}

export interface LogStreamProps {
  events: AgentLogEvent[];
  connected: boolean;
  reconnects: number;
  onClear?: () => void;
  className?: string;
  maxHeight?: number;
}

export function LogStream({
  events,
  connected,
  reconnects,
  onClear,
  className,
  maxHeight,
}: LogStreamProps) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [autoFollow, setAutoFollow] = useState(true);

  // Responsive max-height: caller can still pin an absolute px value,
  // otherwise cap at 50vh (<sm) / 60vh (<md) / 560px (≥md) so the log
  // viewer never blows past half the viewport on narrow devices.
  const isSmUp = useBreakpoint("sm");
  const isMdUp = useBreakpoint("md");
  const resolvedMaxHeight: number | string =
    maxHeight ?? (isMdUp ? 560 : isSmUp ? "60vh" : "50vh");

  const onScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    const distanceFromBottom =
      el.scrollHeight - el.scrollTop - el.clientHeight;
    setAutoFollow(distanceFromBottom < 16);
  }, []);

  useEffect(() => {
    if (!autoFollow) return;
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
  }, [events, autoFollow]);

  return (
    <div
      className={cn(
        "flex flex-col rounded-md border border-border bg-card",
        className,
      )}
    >
      <div className="flex items-center gap-2 border-b border-border px-3 py-1.5 text-xs">
        <Radio
          className={cn(
            "size-3",
            connected ? "text-emerald-500" : "text-muted-foreground",
          )}
        />
        <span className="text-muted-foreground">
          {connected
            ? "stream connected"
            : reconnects > 0
              ? `reconnecting (attempt ${reconnects})`
              : "stream offline"}
        </span>
        <span className="ml-auto font-mono text-[10px] text-muted-foreground">
          {events.length} events
        </span>
        {onClear && (
          <Button size="sm" variant="ghost" onClick={onClear}>
            <Eraser className="size-3" />
            Clear
          </Button>
        )}
        <Button
          size="sm"
          variant={autoFollow ? "ghost" : "outline"}
          onClick={() => {
            setAutoFollow(true);
            const el = scrollRef.current;
            if (el) el.scrollTop = el.scrollHeight;
          }}
          title={autoFollow ? "Auto-follow on" : "Resume auto-follow"}
        >
          <RefreshCcw className="size-3" />
          {autoFollow ? "Following" : "Follow"}
        </Button>
      </div>
      <div
        ref={scrollRef}
        onScroll={onScroll}
        className="overflow-y-auto px-3 py-2 font-mono text-[10px] leading-tight sm:text-xs sm:leading-snug"
        style={{ maxHeight: resolvedMaxHeight }}
      >
        {events.length === 0 ? (
          <p className="py-6 text-center text-muted-foreground">
            No events yet — waiting for the agent to write to the audit log.
          </p>
        ) : (
          <ul className="grid gap-0.5">
            {events.map((e, idx) => (
              <li key={`${e.ts ?? "no-ts"}-${idx}`} className="flex gap-2">
                <span className="shrink-0 text-muted-foreground">
                  {formatTs(e.ts)}
                </span>
                <span className="shrink-0 font-medium">{e.event}</span>
                <span className="truncate text-muted-foreground">
                  {previewRefs(e.ref_ids)}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
