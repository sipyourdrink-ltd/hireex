/* Derives aggregate counters from streamed log lines.
 *
 * Parses `v ingest cycle · ... fetched=N saved=N dup=N off-topic=N
 * llm-filtered=N failed=N` summaries and rolls them up for display
 * in a live stat strip above the LogViewer. */
"use client";

import { useMemo } from "react";

export interface LogStats {
  totalFetched: number;
  totalSaved: number;
  totalDup: number;
  totalOffTopic: number;
  totalFailed: number;
  totalLLMFiltered: number;
  cycles: number;
  lastCycleAt: string | null;
  /** Most recent cycle's per-metric counts, for "last cycle" deltas. */
  last: CycleCounts | null;
  /** Second-most-recent cycle's counts, used as the delta baseline. */
  prev: CycleCounts | null;
}

export interface CycleCounts {
  fetched: number;
  saved: number;
  dup: number;
  offTopic: number;
  llmFiltered: number;
  failed: number;
}

// Match both ``v ingest cycle`` and ``v score cycle`` so the shared
// StatStrip renders on both /ingest and /score. The keyed counters below
// are generic (fetched/saved/dup/…); score-side lines that omit a key
// contribute 0 for that key which is the correct roll-up behaviour.
const CYCLE_RE = /^v (?:ingest|score) cycle\b/;
const TIME_RE = /^(\d\d:\d\d:\d\d(?:[.,]\d+)?)/;
const FIELD_RES: Record<keyof CycleCounts, RegExp> = {
  fetched: /\bfetched=(\d+)/,
  saved: /\bsaved=(\d+)/,
  dup: /\bdup=(\d+)/,
  offTopic: /\boff-topic=(\d+)/,
  llmFiltered: /\bllm-filtered=(\d+)/,
  failed: /\bfailed=(\d+)/,
};

function parseCycle(line: string): CycleCounts | null {
  if (!CYCLE_RE.test(line)) return null;
  const counts: CycleCounts = {
    fetched: 0,
    saved: 0,
    dup: 0,
    offTopic: 0,
    llmFiltered: 0,
    failed: 0,
  };
  (Object.keys(FIELD_RES) as (keyof CycleCounts)[]).forEach((k) => {
    const m = FIELD_RES[k].exec(line);
    if (m) counts[k] = Number(m[1]);
  });
  return counts;
}

/** Scan back from `startIdx` for the nearest preceding timestamp. */
function findTimeNear(lines: string[], startIdx: number): string | null {
  for (let i = startIdx; i >= Math.max(0, startIdx - 10); i--) {
    const m = TIME_RE.exec(lines[i]);
    if (m) return m[1];
  }
  return null;
}

export function useLogStats(lines: string[]): LogStats {
  return useMemo(() => {
    const totals: CycleCounts = {
      fetched: 0,
      saved: 0,
      dup: 0,
      offTopic: 0,
      llmFiltered: 0,
      failed: 0,
    };
    let cycles = 0;
    let last: CycleCounts | null = null;
    let prev: CycleCounts | null = null;
    let lastCycleAt: string | null = null;

    for (let i = 0; i < lines.length; i++) {
      const c = parseCycle(lines[i]);
      if (!c) continue;
      totals.fetched += c.fetched;
      totals.saved += c.saved;
      totals.dup += c.dup;
      totals.offTopic += c.offTopic;
      totals.llmFiltered += c.llmFiltered;
      totals.failed += c.failed;
      cycles += 1;
      prev = last;
      last = c;
      lastCycleAt = findTimeNear(lines, i);
    }

    return {
      totalFetched: totals.fetched,
      totalSaved: totals.saved,
      totalDup: totals.dup,
      totalOffTopic: totals.offTopic,
      totalFailed: totals.failed,
      totalLLMFiltered: totals.llmFiltered,
      cycles,
      lastCycleAt,
      last,
      prev,
    };
  }, [lines]);
}
