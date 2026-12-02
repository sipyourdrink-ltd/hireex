/* Centralised plain-language copy for every agent-scheduling surface.
 *
 *  Backend enums still use "daemon" / "session" (see
 *  `core/agents/schemas.py::AgentMode`) — those strings ride the HTTP
 *  boundary and must not change. User-facing labels live here so the
 *  rendered UI never leaks the implementation vocabulary.
 *
 *  Acceptance contract (T-502): `rg -n '\bdaemon\b' web/src` returns zero
 *  hits in user-visible copy. The keys below intentionally mirror the
 *  mode enum names so call-sites can look them up by backend value; the
 *  *values* are the strings the DOM gets. */

import type { AgentMode } from "@/lib/agent/types";

export const MODE_LABELS: Readonly<Record<AgentMode, string>> = {
  daemon: "Always looking",
  session: "Hunt when I say",
} as const;

export const MODE_DESCRIPTIONS: Readonly<Record<AgentMode, string>> = {
  daemon: "Checks every ~30 min and saves anything new.",
  session: "Does nothing unless you click Hunt now.",
} as const;

export const BUTTON_LABELS = {
  start_daemon: "Turn it on",
  stop_daemon: "Turn it off",
  start_session: "Hunt now",
  pause: "Pause for a bit",
  resume: "Keep going",
} as const;

/** Four mutually-exclusive states the `AgentStatusPill` can render. */
export type AgentActivityState = "off" | "paused" | "always" | "hunting";

export const PILL_LABELS: Readonly<Record<AgentActivityState, string>> = {
  off: "Off",
  paused: "Paused",
  always: "Looking",
  hunting: "Hunting now",
} as const;

export const PILL_HINTS: Readonly<Record<AgentActivityState, string>> = {
  off: "click to turn on",
  paused: "last find —",
  always: "started —",
  hunting: "in progress",
} as const;

/** Plain-language block shown above the budget bars on /agent/overview. */
export const OVERVIEW_EXPLAINER = {
  title: "What the agent is doing",
  body: "Every time it runs, the research agent walks a handful of signal channels (cited sources, funding lists, batch announcements), turns each into a search query, fetches the results, and decides which records are worth scoring. It stops when one of three budgets is hit — time, HTTP calls, or tokens — so cost never runs away.",
} as const;

export const CONTROLS_COPY = {
  modeGroupLabel: "Agent mode",
  modeGroupHint: "Pick how the agent finds jobs for you.",
  huntNowTitle: "Hunt now",
  huntNowHint: "Run one burst with the limits you pick here.",
  huntDurationLabel: "How long?",
  huntJobsLabel: "How many jobs max?",
  moreSettingsToggle: "More settings",
  moreSettingsHint: "Raw budgets for tokens and HTTP calls.",
  tokensLabel: "Token budget",
  httpLabel: "HTTP call budget",
} as const;

export const SHORTCUT_HINTS = {
  huntNow: "Hunt now",
  huntNowKey: "h",
} as const;

/** Hunt-now duration presets surfaced in the Controls page. */
export const HUNT_DURATION_PRESETS: ReadonlyArray<{
  label: string;
  wallSeconds: number;
}> = [
  { label: "10 min", wallSeconds: 10 * 60 },
  { label: "20 min", wallSeconds: 20 * 60 },
  { label: "30 min", wallSeconds: 30 * 60 },
] as const;

/** Hunt-now job-count presets. Stored as a soft cap the coordinator uses
 *  to scale the HTTP budget; persisted through `http_calls` on the
 *  `SessionRunBudget` payload (one fetch per job + pagination headroom). */
export const HUNT_JOB_PRESETS: ReadonlyArray<{
  label: string;
  jobsMax: number;
  httpCalls: number;
}> = [
  { label: "50", jobsMax: 50, httpCalls: 100 },
  { label: "100", jobsMax: 100, httpCalls: 200 },
  { label: "200", jobsMax: 200, httpCalls: 400 },
] as const;
