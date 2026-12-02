/* MT-954 — User-facing agent run visualizer (the WOW-fishka).
 * Four agent role tiles cycle a curated narration catalogue every
 * 2-4 s. Brand: cream/peach/terracotta, dissolve only, 1-px cursor
 * pulse on the active tile (≤0.6 Hz). `prefers-reduced-motion: reduce`
 * collapses to static. ≥24 h staleness → "last activity" line. */
"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useLocale } from "next-intl";

import { AgentRoleTile } from "@/components/agent/AgentRoleTile";
import {
  type CyclerState,
  formatLastActivity,
  initialState,
  nextState,
  STALE_THRESHOLD_MINUTES,
} from "@/components/agent/agent-narration-cycler";
import {
  AGENT_ROLES,
  NARRATION_CATALOGUE,
  type Locale as NarrationLocale,
} from "@/data/agent-narration";
import { cn } from "@/lib/utils";

const nextDelay = (): number => 2000 + Math.floor(Math.random() * 2000);

function usePrefersReducedMotion(): boolean {
  const [reduced, setReduced] = useState<boolean>(() => {
    if (typeof window === "undefined") return false;
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  });
  useEffect(() => {
    if (typeof window === "undefined") return undefined;
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const onChange = (e: MediaQueryListEvent): void => setReduced(e.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);
  return reduced;
}

const narrationLocale = (l: string): NarrationLocale => (l === "ru" ? "ru" : "en");

export interface AgentRunVisualizerProps {
  /** Minutes since the user's most recent agent_runs row, or null. */
  readonly staleMinutes: number | null;
}

function snapshotLines(s: CyclerState, l: NarrationLocale) {
  const out = {} as Record<(typeof AGENT_ROLES)[number], string>;
  for (const role of AGENT_ROLES) {
    const r = s.lastIndices[role];
    out[role] = NARRATION_CATALOGUE[role][l][r.length === 0 ? 0 : r[r.length - 1]];
  }
  out[s.role] = s.line;
  return out;
}

export function AgentRunVisualizer({
  staleMinutes,
}: AgentRunVisualizerProps): React.ReactElement {
  const locale = useMemo(() => narrationLocale(useLocale()), []);
  const reduced = usePrefersReducedMotion();
  const [state, setState] = useState<CyclerState>(() => initialState(locale));
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const isStale =
    staleMinutes === null || staleMinutes >= STALE_THRESHOLD_MINUTES;

  useEffect(() => setState(initialState(locale)), [locale]);

  useEffect(() => {
    if (isStale) return undefined;
    let cancelled = false;
    const tick = (): void => {
      timerRef.current = setTimeout(() => {
        if (cancelled) return;
        setState((prev) => {
          const e = nextState(prev, { locale, staleMinutes });
          return e.kind === "active" ? e.state : prev;
        });
        tick();
      }, nextDelay());
    };
    tick();
    return () => {
      cancelled = true;
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, [isStale, locale, staleMinutes]);

  if (isStale) {
    return (
      <section
        data-test-id="agent-visualizer-stale"
        aria-label="Agent activity"
        className={cn(
          "rounded-md border px-3 py-2.5",
          "border-[color:var(--brand-border)] bg-[color:var(--color-surface)]",
        )}
      >
        <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-[color:var(--color-ink-65)]">
          {locale === "ru" ? "Команда агентов" : "Agent team"}
        </p>
        <p className="mt-1 text-[12px] text-[color:var(--color-ink-65)]">
          {formatLastActivity(staleMinutes, locale)}{" — "}
          <span className="text-[color:var(--color-ink-45)]">
            {locale === "ru" ? "потяните вниз, чтобы обновить" : "pull-to-refresh"}
          </span>
        </p>
      </section>
    );
  }

  const lines = snapshotLines(state, locale);
  return (
    <section data-test-id="agent-visualizer" aria-label="Agent team activity" className="grid gap-2">
      {/* Mobile: single active-role bar; hidden tiles still cycle. */}
      <div className="sm:hidden">
        <AgentRoleTile role={state.role} active line={state.line} locale={locale} prefersReducedMotion={reduced} />
      </div>
      {/* Desktop: four-up grid. */}
      <div className="hidden gap-2 sm:grid sm:grid-cols-2 lg:grid-cols-4">
        {AGENT_ROLES.map((role) => (
          <AgentRoleTile
            key={role}
            role={role}
            active={state.role === role}
            line={lines[role]}
            locale={locale}
            prefersReducedMotion={reduced}
          />
        ))}
      </div>
    </section>
  );
}
