/* MT-954 — Score-page wrapper around AgentRunVisualizer. Replaces
 * the legacy "Pipeline paused" banner; gated behind
 * `enable_agent_visualizer` for per-user A/B rollback. Reads
 * `last_activity_at` off /agent/status (with fallback to
 * `last_tick_ts` for older deploys) and threads minutes-since to
 * the visualizer for its 24 h honesty gate. */
"use client";

import { useMemo } from "react";

import { AgentRunVisualizer } from "@/components/agent/AgentRunVisualizer";
import { useAgentStatus } from "@/hooks/agent/useAgentStatus";
import { useFeature } from "@/lib/features";

function readLastActivityIso(payload: unknown): string | null {
  if (typeof payload !== "object" || payload === null) return null;
  const v = (payload as Record<string, unknown>)["last_activity_at"];
  if (typeof v === "string") return v;
  const t = (payload as Record<string, unknown>)["last_tick_ts"];
  return typeof t === "string" ? t : null;
}

function minutesSince(iso: string | null): number | null {
  if (!iso) return null;
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return null;
  return Math.max(0, Math.floor((Date.now() - ts) / 60_000));
}

export function AgentStrip(): React.ReactElement | null {
  const enabled = useFeature("enable_agent_visualizer");
  const { data } = useAgentStatus({ enabled });
  const staleMinutes = useMemo(
    () => minutesSince(readLastActivityIso(data)),
    [data],
  );
  if (!enabled) return null;
  return <AgentRunVisualizer staleMinutes={staleMinutes} />;
}
