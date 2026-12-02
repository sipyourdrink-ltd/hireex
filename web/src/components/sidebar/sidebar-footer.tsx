/* Sidebar footer with API health indicator and optional env badge.
 *
 * Polls GET {NEXT_PUBLIC_API_BASE}/health every 10s and renders a green dot
 * when reachable, red when not. When the sidebar is collapsed only the dot
 * is shown — collapsed-tooltip is the full status string.
 *
 * `mobileOpen` overrides `collapsed` — when the drawer is open on mobile we
 * always render the expanded footer (label + glyph) since the drawer is wide
 * enough to fit it.
 *
 * NEXT_PUBLIC_ENV controls the env pill:
 *   "prod" (or unset in prod builds) → no badge
 *   "staging"                        → grey "staging" pill
 *   "dev" / undefined                → grey "dev" pill
 */
"use client";

import { useEffect, useRef, useState } from "react";

import { cn } from "@/lib/utils";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE ?? "http://127.0.0.1:8000";
const APP_ENV = process.env.NEXT_PUBLIC_ENV ?? "dev";
const POLL_MS = 10_000;

type Health = "ok" | "down" | "unknown";

/** Renders a small env pill for non-prod builds; returns null in prod. */
function EnvBadge() {
  if (APP_ENV === "prod") return null;
  return (
    <span className="ml-auto rounded px-1 py-0.5 text-[10px] font-medium leading-none bg-muted text-muted-foreground">
      {APP_ENV}
    </span>
  );
}

async function probeHealth(signal: AbortSignal): Promise<Health> {
  try {
    const res = await fetch(`${API_BASE}/health`, {
      method: "GET",
      cache: "no-store",
      signal,
    });
    return res.ok ? "ok" : "down";
  } catch {
    return "down";
  }
}

export type SidebarFooterProps = {
  collapsed: boolean;
  /** When the mobile drawer is open, render the expanded footer. */
  mobileOpen?: boolean;
};

export function SidebarFooter({ collapsed, mobileOpen = false }: SidebarFooterProps) {
  const [health, setHealth] = useState<Health>("unknown");
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    const controller = new AbortController();

    const tick = async () => {
      const next = await probeHealth(controller.signal);
      if (mounted.current) setHealth(next);
    };

    tick();
    const id = window.setInterval(tick, POLL_MS);
    return () => {
      mounted.current = false;
      controller.abort();
      window.clearInterval(id);
    };
  }, []);

  const ok = health === "ok";
  const dotClass = ok
    ? "bg-emerald-500"
    : health === "down"
      ? "bg-red-500"
      : "bg-muted-foreground/40";
  const glyph = ok ? "●" : "○";
  const tooltip = ok ? "API reachable" : health === "down" ? "API unreachable" : "Checking API…";
  const showExpanded = mobileOpen || !collapsed;

  if (!showExpanded) {
    return (
      <div
        className="flex h-9 items-center justify-center border-t border-sidebar-border pb-[env(safe-area-inset-bottom)]"
        title={tooltip}
      >
        <span
          aria-label={tooltip}
          className={cn("size-2 rounded-full transition-colors duration-150", dotClass)}
        />
      </div>
    );
  }

  return (
    <div
      className="flex items-center gap-2 border-t border-sidebar-border p-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] text-xs text-muted-foreground"
      title={tooltip}
    >
      <span
        aria-hidden
        className={cn(
          "font-mono text-[10px] leading-none transition-colors duration-150",
          ok ? "text-emerald-500" : health === "down" ? "text-red-500" : "text-muted-foreground/60",
        )}
      >
        {glyph}
      </span>
      <span className="truncate">HireEx</span>
      <EnvBadge />
    </div>
  );
}
