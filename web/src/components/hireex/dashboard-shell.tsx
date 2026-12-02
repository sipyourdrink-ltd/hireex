"use client";

/**
 * DashboardShell — page layout composition for the `/triage` route.
 *
 * Structure:
 *   ┌─ top bar (logo · search · run mode toggle · theme) ──────────────┐
 *   │  (wraps to two rows on phones; nav lives in the sidebar drawer)  │
 *   │  Good morning, {name}.                                           │  ← Instrument Serif h1
 *   │  pipeline is scoring · 1,204 in queue                            │  ← mono eyebrow
 *   ├──────────────────────────────────────────────────────────────────┤
 *   │  StatsStrip (5 KPIs)                                             │
 *   ├──────────────────────────────────────────────────────────────────┤
 *   │  Filters row  (score slider · date · source · status popovers)   │
 *   ├──────────────────────────────────────────────────────────────────┤
 *   │  TanStack Table (rows)                                           │
 *   ├──────────────────────────────────────────────────────────────────┤
 *   │  Sticky bulk-action bar (appears when rows selected)             │
 *   └──────────────────────────────────────────────────────────────────┘
 *
 * Wires: useHotkeys for j/k, a/s/n/i/o/r/e, g+letter, ?, ⌘K palette.
 * TanStack Query for rows + stats + run-state. Zustand for selection + filters.
 *
 * This file is the *shell* — the actual table, filter popovers, and hotkey
 * hooks are separate modules. See HANDOFF.md for the full file tree.
 */

import { cn } from "@/lib/utils";
import { useEntitlement } from "@/lib/entitlements";
import { StatsStrip, type Stat } from "./stats-strip";
import { Button } from "@/components/ui/button";
import { Flame, Search, Command, Sun, Moon } from "lucide-react";

export interface DashboardShellProps {
  userName: string;
  runState: "idle" | "running" | "paused";
  queueDepth: number;
  /** Legacy 5-card stats rail. Ignored when ``headline`` is provided
   *  (T-504 storytelling redesign). */
  stats: Stat[];
  /** T-504 narrative block + optional secondary row. When set, takes
   *  priority over ``stats`` so the homepage reads as a story instead
   *  of a KPI rail. */
  headline?: React.ReactNode;
  /** Secondary row rendered under ``headline`` (3-card summary). */
  secondaryRow?: React.ReactNode;
  filters: React.ReactNode;
  table:   React.ReactNode;
  bulkBar?: React.ReactNode;
  onToggleRun: () => void;
  onOpenPalette: () => void;
  onToggleTheme: () => void;
  theme: "light" | "dark";
  /** MT-309 — count of Apply / Skip commits the user made today. The
   *  shell surfaces a slim "🔥 N decisions today" strip below the
   *  greeting when ``actionsToday >= 1`` — the daily-aggregate peak
   *  Duolingo / Headspace use to drive day-2 retention. ``undefined``
   *  hides the strip entirely (legacy callers, non-/triage surfaces). */
  actionsToday?: number;
}

export function DashboardShell({
  userName,
  runState,
  queueDepth,
  stats,
  headline,
  secondaryRow,
  filters,
  table,
  bulkBar,
  onToggleRun,
  onOpenPalette,
  onToggleTheme,
  theme,
  actionsToday,
}: DashboardShellProps) {
  const greeting = greetingForHour(new Date().getHours());
  // T-510: pipeline state + Start/Pause are operator-only affordances.
  // Non-admins were seeing the "pipeline paused" eyebrow (internal state
  // leak) and a Start/Pause button that 403s on click (broken UX). Gate
  // both behind ``isAdmin`` so civilian sessions get a neutral eyebrow
  // and never see the toggle. The hook reads from ``/auth/me`` and
  // returns ``false`` while loading or unauthenticated, so we fail
  // closed during first paint.
  const isAdmin = useEntitlement("admin");
  const runLabel =
    runState === "running" ? "pipeline is scoring"
    : runState === "paused" ? "pipeline paused"
    : "pipeline idle";
  const runTone =
    runState === "running" ? "text-[color:var(--tier-applied)]"
    : runState === "paused" ? "text-[color:var(--tier-maybe)]"
    : "text-muted-foreground";

  return (
    <div className="flex min-h-dvh flex-col bg-background text-foreground">
      {/* Top bar — wraps on mobile so logo sits above search + actions.
          In-bar nav (Triage / Ingest / Logs / Settings) is intentionally
          dropped; the chrome/sidebar agent supplies the navigation drawer. */}
      <header className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-border bg-background/80 px-4 py-3 backdrop-blur sm:px-6">
        <a href="/" className="flex items-center gap-2" aria-label="HireEx home">
          {/* Brand mark — the lockup carries its own wordmark, so we only render
              the tile here and keep the sibling <span> as the SSR / no-image
              fallback. The lockup variants live under /brand for reference. */}
          <LogoMark />
          <span className="font-display text-xl">hire<em className="text-[color:var(--tier-next)] not-italic-but-serif italic">ex</em></span>
        </a>
        {/* ml-auto on sm+ keeps the desktop right-alignment byte-identical.
            On mobile the actions cluster takes its own row via flex-wrap. */}
        <div className="flex w-full items-center gap-2 sm:ml-auto sm:w-auto">
          <Button
            variant="outline"
            size="sm"
            onClick={onOpenPalette}
            className="flex-1 justify-start gap-2 sm:flex-none"
          >
            <Search className="size-3.5" />
            <span className="truncate text-muted-foreground">
              <span className="sm:hidden">Search</span>
              <span className="hidden sm:inline">Search jobs, commands…</span>
            </span>
            <kbd className="ml-auto hidden items-center gap-0.5 rounded border border-border bg-muted px-1.5 font-mono text-[10px] text-muted-foreground sm:ml-4 sm:flex">
              <Command className="size-3" />K
            </kbd>
          </Button>
          {isAdmin ? (
            <Button
              variant={runState === "running" ? "default" : "outline"}
              size="sm"
              onClick={onToggleRun}
              className="shrink-0"
            >
              <span className="sm:hidden">{runState === "running" ? "Pause" : "Start"}</span>
              <span className="hidden sm:inline">{runState === "running" ? "Pause pipeline" : "Start pipeline"}</span>
            </Button>
          ) : null}
          <Button variant="ghost" size="icon" onClick={onToggleTheme} aria-label="Toggle theme" className="shrink-0">
            {theme === "dark" ? <Sun className="size-4" /> : <Moon className="size-4" />}
          </Button>
        </div>
      </header>

      {/* Greeting — heading scales 3xl → 4xl → 5xl so it never steals
          the viewport on phones yet keeps its editorial weight on desktop. */}
      <section className="px-4 pb-5 pt-6 sm:px-6 sm:pt-8">
        {/* T-510: admin sees raw pipeline state ("pipeline paused · 1,204
            in queue"). Non-admin gets a quieter user-facing line — same
            element/typography so the band stays balanced. */}
        {isAdmin ? (
          <p className={cn("font-mono text-[11px] uppercase tracking-[0.16em]", runTone)}>
            {runLabel} · {queueDepth.toLocaleString()} in queue
          </p>
        ) : (
          <p className="font-mono text-[11px] uppercase tracking-[0.16em] text-muted-foreground">
            today&apos;s roles · {queueDepth.toLocaleString()} in queue
          </p>
        )}
        <h1 className="mt-1 break-words font-display text-3xl font-normal tracking-tight text-foreground sm:text-4xl lg:text-5xl">
          {greeting}, <span className="italic text-[color:var(--tier-next)]">{userName}</span>.
        </h1>
        {typeof actionsToday === "number" && actionsToday >= 1 ? (
          <StreakStrip actionsToday={actionsToday} />
        ) : null}
      </section>

      {/* Stats — narrative block (T-504) or legacy 5-card rail. When
          ``headline`` is passed, the shell renders the storytelling
          composition (NarrativeHeadline + 3-card secondary). The old
          StatsStrip remains the fallback for routes that haven't
          migrated yet (e.g. /score, owned by T-505). */}
      {headline ? (
        <section className="flex flex-col gap-4 px-4 pb-5 sm:px-6">
          {headline}
          {secondaryRow}
        </section>
      ) : (
        <section className="px-4 pb-5 sm:px-6">
          <StatsStrip stats={stats} />
        </section>
      )}

      {/* Filters — already wraps chip-style; allow horizontal scroll on
          phones when a chip-heavy filter state overflows. */}
      <section className="border-y border-border bg-card/40 px-4 py-3 sm:px-6">
        <div className="-mx-4 overflow-x-auto px-4 sm:mx-0 sm:overflow-visible sm:px-0">
          {filters}
        </div>
      </section>

      {/* Table */}
      <section className="flex-1 px-4 py-4 sm:px-6">{table}</section>

      {/* Bulk bar — sticky bottom; overflow-x-auto so chip-heavy
          selection states stay reachable on 375px. */}
      {bulkBar && (
        <div className="sticky bottom-0 z-10 border-t border-border bg-background/95 px-4 py-3 backdrop-blur sm:px-6">
          <div className="-mx-4 overflow-x-auto px-4 sm:mx-0 sm:overflow-visible sm:px-0">
            {bulkBar}
          </div>
        </div>
      )}
    </div>
  );
}

function LogoMark() {
  return (
    /* Brand v2 mark from /public/brand/hireex-mark.svg. Sizing matches the
       previous inline SVG (size-7) so the header row height is unchanged. */
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src="/brand/hireex-mark.svg"
      alt=""
      width={28}
      height={28}
      className="size-7"
      aria-hidden
    />
  );
}

function greetingForHour(h: number) {
  if (h < 5)  return "Still up";
  if (h < 12) return "Good morning";
  if (h < 18) return "Good afternoon";
  return "Good evening";
}

/** MT-309 — daily-aggregate peak strip rendered below the greeting.
 *
 * Surfaces today's commit count ("🔥 3 decisions today") so the user
 * gets the same dopamine hit Duolingo / Headspace ship below the
 * masthead. The strip stays hidden until the user has committed at
 * least one Apply / Skip action — surfacing "0 decisions today" is
 * deflating, not motivating.
 *
 * Multi-day streak counters require a backend ``last_active_at`` /
 * per-day totals signal that does not yet land via ``GET /jobs/stats``;
 * the strip is intentionally single-day until that pipe ships, so
 * the user is never lied to about a streak the server can't verify.
 */
function StreakStrip({
  actionsToday,
}: {
  actionsToday: number;
}): React.ReactElement {
  const label =
    actionsToday === 1 ? "1 decision today" : `${actionsToday} decisions today`;
  const tone =
    actionsToday >= 20
      ? "text-[color:var(--tier-applied)]"
      : actionsToday >= 10
        ? "text-[color:var(--tier-next)]"
        : "text-muted-foreground";
  return (
    <p
      data-testid="streak-strip"
      className={cn(
        "mt-2 inline-flex items-center gap-1.5 font-mono text-[11px] uppercase tracking-[0.14em]",
        tone,
      )}
    >
      <Flame className="size-3.5" aria-hidden />
      <span>{label}</span>
    </p>
  );
}
