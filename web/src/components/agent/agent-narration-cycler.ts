/* MT-954 — Agent narration cycler. Pure logic, no DOM/React.
 * Always advances on tick; round-robin rotates the active role; a
 * tiny repeat-window prevents identical lines back-to-back. When
 * staleMinutes >= STALE_THRESHOLD_MINUTES (or null), nextState
 * emits `kind: "stale"` so the visualizer can collapse honestly. */

import {
  AGENT_ROLES,
  type AgentRole,
  type Locale,
  NARRATION_CATALOGUE,
} from "../../data/agent-narration";

export const STALE_THRESHOLD_MINUTES = 24 * 60;
const REPEAT_WINDOW = 4;

export interface CyclerState {
  readonly role: AgentRole;
  readonly line: string;
  readonly lastIndices: Readonly<Record<AgentRole, readonly number[]>>;
  readonly cursor: number;
}

export type CyclerEmission =
  | { readonly kind: "active"; readonly state: CyclerState }
  | { readonly kind: "stale"; readonly staleMinutes: number };

export interface CyclerInputs {
  readonly locale: Locale;
  readonly staleMinutes: number | null;
  readonly rng?: () => number;
}

export function initialState(locale: Locale): CyclerState {
  return {
    role: AGENT_ROLES[0],
    line: NARRATION_CATALOGUE[AGENT_ROLES[0]][locale][0],
    lastIndices: { researcher: [], analyst: [], writer: [], reviewer: [] },
    cursor: 0,
  };
}

function pickIndex(
  role: AgentRole,
  locale: Locale,
  recent: readonly number[],
  rng: () => number,
): number {
  const size = NARRATION_CATALOGUE[role][locale].length;
  if (size <= recent.length) return ((recent[recent.length - 1] ?? -1) + 1) % size;
  for (let i = 0; i < 16; i += 1) {
    const idx = Math.floor(rng() * size);
    if (!recent.includes(idx)) return idx;
  }
  for (let idx = 0; idx < size; idx += 1) if (!recent.includes(idx)) return idx;
  return 0;
}

export function nextState(prev: CyclerState, inputs: CyclerInputs): CyclerEmission {
  if (inputs.staleMinutes === null || inputs.staleMinutes >= STALE_THRESHOLD_MINUTES) {
    return { kind: "stale", staleMinutes: inputs.staleMinutes ?? Number.POSITIVE_INFINITY };
  }
  const rng = inputs.rng ?? Math.random;
  const cursor = (prev.cursor + 1) % AGENT_ROLES.length;
  const role = AGENT_ROLES[cursor];
  const recent = prev.lastIndices[role];
  const idx = pickIndex(role, inputs.locale, recent, rng);
  const trimmed = recent.length >= REPEAT_WINDOW ? recent.slice(1) : recent;
  return {
    kind: "active",
    state: {
      role,
      line: NARRATION_CATALOGUE[role][inputs.locale][idx],
      lastIndices: { ...prev.lastIndices, [role]: [...trimmed, idx] },
      cursor,
    },
  };
}

export function formatLastActivity(staleMinutes: number | null, locale: Locale): string {
  if (staleMinutes === null || !Number.isFinite(staleMinutes)) {
    return locale === "ru" ? "Активность не зафиксирована" : "No recorded activity yet";
  }
  const m = Math.max(0, Math.floor(staleMinutes));
  const days = Math.floor(m / (24 * 60));
  const hours = Math.floor((m % (24 * 60)) / 60);
  const mins = m % 60;
  const L =
    locale === "ru"
      ? { d: "д", h: "ч", m: "м", prefix: "Последняя активность", suffix: "назад" }
      : { d: "d", h: "h", m: "m", prefix: "Last activity", suffix: "ago" };
  const parts: string[] = [];
  if (days > 0) parts.push(`${days}${L.d}`);
  if (hours > 0) parts.push(`${hours}${L.h}`);
  if (days === 0 && mins > 0) parts.push(`${mins}${L.m}`);
  if (parts.length === 0) parts.push(`0${L.m}`);
  return `${L.prefix}: ${parts.join(" ")} ${L.suffix}`;
}
