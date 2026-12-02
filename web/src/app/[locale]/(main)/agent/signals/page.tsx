/* Signals subsection — feed with channel + since filters. */
"use client";

import { useMemo, useState } from "react";

import { SignalFeed } from "@/components/agent/SignalFeed";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useAgentSignals } from "@/hooks/agent/useAgentSignals";
import type { SignalDTO } from "@/lib/agent/types";

const CHANNEL_OPTIONS = [
  { value: "", label: "All" },
  { value: "google", label: "google" },
  { value: "linkedin", label: "linkedin" },
  { value: "duckduckgo", label: "duckduckgo" },
  { value: "hn", label: "hn" },
  { value: "twitter", label: "twitter" },
  { value: "greenhouse", label: "greenhouse" },
  { value: "lever", label: "lever" },
] as const;

function isoFromDateInput(value: string): string | null {
  if (!value) return null;
  // <input type="date"> emits YYYY-MM-DD; coerce to a UTC midnight ISO so
  // the FastAPI handler parses it as a `datetime`.
  const parsed = new Date(`${value}T00:00:00Z`);
  return Number.isNaN(parsed.getTime()) ? null : parsed.toISOString();
}

function uniqueChannels(items: SignalDTO[]): string[] {
  const set = new Set<string>();
  for (const s of items) set.add(s.source_channel);
  return Array.from(set).sort();
}

export default function AgentSignalsPage() {
  const [channel, setChannel] = useState<string>("");
  const [sinceDate, setSinceDate] = useState<string>("");

  const sinceIso = useMemo(() => isoFromDateInput(sinceDate), [sinceDate]);
  const { data, isPending, isError, refetch } = useAgentSignals({
    channel: channel || null,
    since: sinceIso,
  });
  const observedChannels = useMemo(
    () => uniqueChannels(data?.items ?? []),
    [data],
  );

  return (
    <div className="grid gap-3">
      <div className="flex flex-wrap items-end gap-3 rounded-md border border-border bg-card px-3 py-3">
        <div className="grid w-full gap-1 sm:w-auto">
          <Label htmlFor="channel" className="text-[10px] uppercase">
            Channel
          </Label>
          <select
            id="channel"
            value={channel}
            onChange={(e) => setChannel(e.target.value)}
            className="h-11 w-full rounded-md border border-input bg-transparent px-2 text-sm sm:h-9 sm:w-auto"
          >
            {CHANNEL_OPTIONS.map((opt) => (
              <option key={opt.value || "any"} value={opt.value}>
                {opt.label}
              </option>
            ))}
            {observedChannels
              .filter(
                (c) => !CHANNEL_OPTIONS.some((opt) => opt.value === c),
              )
              .map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
          </select>
        </div>
        <div className="grid w-full gap-1 sm:w-auto">
          <Label htmlFor="since" className="text-[10px] uppercase">
            Since
          </Label>
          <Input
            id="since"
            type="date"
            value={sinceDate}
            onChange={(e) => setSinceDate(e.target.value)}
            className="h-11 w-full sm:h-9 sm:w-[10rem]"
          />
        </div>
        <span className="flex w-full items-center gap-2 text-xs text-muted-foreground sm:ml-auto sm:w-auto">
          <Badge variant="outline">{data?.total ?? 0} total</Badge>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => refetch()}
            className="ml-auto min-h-[44px] sm:ml-0 sm:min-h-0"
          >
            Refresh
          </Button>
        </span>
      </div>

      {isPending ? (
        <p className="text-xs text-muted-foreground">Loading signals…</p>
      ) : isError ? (
        <p className="text-xs text-destructive">Failed to load signals.</p>
      ) : (
        <SignalFeed signals={data?.items ?? []} />
      )}
    </div>
  );
}
