/* Horizontal sub-nav that switches between the seven /agent subsections.
 *
 *  Active state derives from `usePathname`. The Overview slot owns both
 *  `/agent` and `/agent/overview` so a redirect from the root doesn't
 *  blank the highlight while it's resolving.
 *
 *  Mobile behaviour (<md): the nav is a horizontal scroll list with
 *  `scroll-snap-type: x mandatory` so each tab snaps to the leading edge
 *  when the user swipes. On initial mount we scroll the active tab into
 *  view so landing on a deep link (e.g. `/agent/logs`) doesn't leave the
 *  highlight off-screen. The underline indicator stays with the active
 *  tab even while the user scrolls because the mark is the button's own
 *  bottom border — no separate track to keep in sync. */
"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef } from "react";

import { cn } from "@/lib/utils";

interface SubNavItem {
  href: string;
  label: string;
  matches: (path: string) => boolean;
}

const ITEMS: readonly SubNavItem[] = [
  {
    href: "/agent/overview",
    label: "Overview",
    matches: (p) => p === "/agent" || p.startsWith("/agent/overview"),
  },
  {
    href: "/agent/controls",
    label: "Controls",
    matches: (p) => p.startsWith("/agent/controls"),
  },
  {
    href: "/agent/companies",
    label: "Companies",
    matches: (p) => p.startsWith("/agent/companies"),
  },
  {
    href: "/agent/signals",
    label: "Signals",
    matches: (p) => p.startsWith("/agent/signals"),
  },
  {
    href: "/agent/queries",
    label: "Queries",
    matches: (p) => p.startsWith("/agent/queries"),
  },
  {
    href: "/agent/probes",
    label: "Probes",
    matches: (p) => p.startsWith("/agent/probes"),
  },
  {
    href: "/agent/logs",
    label: "Logs",
    matches: (p) => p.startsWith("/agent/logs"),
  },
] as const;

export function AgentSubNav() {
  const pathname = usePathname() ?? "";
  const navRef = useRef<HTMLElement | null>(null);
  const activeRef = useRef<HTMLAnchorElement | null>(null);

  // On mount (and whenever the active path changes) scroll the selected
  // tab into view inside the scroll container so the user always sees
  // the current subsection under a narrow viewport.
  useEffect(() => {
    const active = activeRef.current;
    const nav = navRef.current;
    if (!active || !nav) return;
    const navRect = nav.getBoundingClientRect();
    const activeRect = active.getBoundingClientRect();
    if (
      activeRect.left < navRect.left ||
      activeRect.right > navRect.right
    ) {
      active.scrollIntoView({
        behavior: "auto",
        inline: "center",
        block: "nearest",
      });
    }
  }, [pathname]);

  return (
    <nav
      ref={navRef}
      aria-label="Agent subsections"
      className={cn(
        "flex gap-1 overflow-x-auto border-b border-border",
        "[scrollbar-width:none] [-ms-overflow-style:none]",
        "[&::-webkit-scrollbar]:hidden",
        "md:overflow-visible",
      )}
      style={{
        WebkitOverflowScrolling: "touch",
        scrollSnapType: "x mandatory",
      }}
    >
      {ITEMS.map((item) => {
        const active = item.matches(pathname);
        return (
          <Link
            key={item.href}
            href={item.href}
            ref={active ? activeRef : undefined}
            aria-current={active ? "page" : undefined}
            className={cn(
              "relative -mb-px shrink-0 px-3 py-2 text-sm transition-colors",
              "min-h-[44px] inline-flex items-center", // 44px touch target
              "[scroll-snap-align:start]",
              active
                ? "border-b-2 border-foreground font-medium text-foreground"
                : "border-b-2 border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {item.label}
          </Link>
        );
      })}
    </nav>
  );
}
