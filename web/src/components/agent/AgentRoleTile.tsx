/* MT-954 — One agent role tile. Pure presentation; owns no
 * timers/fetches. Renders the role label, current narration line,
 * and a 1-px cursor block-pulse on the active tile's border. When
 * `prefersReducedMotion` is true the pulse + line-in dissolve
 * classes drop, yielding a static text surface. */
"use client";

import { type AgentRole, type Locale, ROLE_LABELS } from "@/data/agent-narration";
import { cn } from "@/lib/utils";

export interface AgentRoleTileProps {
  readonly role: AgentRole;
  readonly active: boolean;
  readonly line: string;
  readonly locale: Locale;
  readonly prefersReducedMotion: boolean;
}

export function AgentRoleTile({
  role,
  active,
  line,
  locale,
  prefersReducedMotion,
}: AgentRoleTileProps): React.ReactElement {
  const label = ROLE_LABELS[role][locale] ?? ROLE_LABELS[role].en;
  return (
    <article
      data-role={role}
      data-active={active}
      aria-live={active ? "polite" : "off"}
      className={cn(
        "relative flex flex-col gap-1 rounded-md border px-3 py-2.5",
        "border-[color:var(--brand-border)] bg-[color:var(--color-surface)]",
        "transition-[background-color,border-color]",
        prefersReducedMotion ? "" : "duration-300 ease-out",
        active && "border-[color:var(--brand-terracotta)] bg-[color:var(--color-paper)]",
      )}
    >
      <header className="flex items-center justify-between gap-2">
        <h3 className="font-mono text-[10px] uppercase tracking-[0.16em] text-[color:var(--color-ink-65)]">
          {label}
        </h3>
        <span
          aria-hidden
          className={cn(
            "inline-block h-2 w-[3px] rounded-[1px]",
            active ? "bg-[color:var(--brand-terracotta)]" : "bg-transparent",
            active && !prefersReducedMotion && "animate-agent-tile-cursor",
          )}
        />
      </header>
      {/* `key` forces unmount/remount on swap so the dissolve fires. */}
      <p
        key={prefersReducedMotion ? line : `${role}-${line}`}
        className={cn(
          "min-h-[1.25rem] text-[12px] leading-snug text-[color:var(--color-ink)]",
          prefersReducedMotion ? "" : "animate-agent-tile-line-in",
        )}
      >
        {line}
      </p>
    </article>
  );
}
