/* MT-10 — Advanced sub-shell.
 *
 * The Advanced surface is the home for every power-user editor that
 * used to live at the top level (`/ingest`, `/score`, `/agent`).
 *
 * MT-330: gating shifted from a localStorage toggle (any signed-in
 * user could flip it from the user-menu) to a server-trusted
 * ``useEntitlement("admin")`` predicate. Free / Plus / Pro / Nerd
 * Pack subscribers redirect to ``/`` regardless of any leftover
 * localStorage flag. Admins (regular or ultra) keep access — they
 * navigate through the user-menu's Admin link.
 *
 * Layout: a left rail with five entries (Queries / Sources / Scoring /
 * Agents / Flows) and the page body to the right. View-all / edit-Pro
 * is enforced inside each child page via `<DisabledIfBelow>` — the
 * layout itself is plan-agnostic so every tier sees the same shell.
 */
"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";

import { useCurrentUser } from "@/lib/auth";
import { useEntitlement } from "@/lib/entitlements";
import { cn } from "@/lib/utils";

interface NavItem {
  href: string;
  label: string;
  matches: (path: string) => boolean;
}

const NAV: readonly NavItem[] = [
  {
    href: "/advanced/queries",
    label: "Queries",
    matches: (p) => p.startsWith("/advanced/queries"),
  },
  {
    href: "/advanced/sources",
    label: "Sources",
    matches: (p) => p.startsWith("/advanced/sources"),
  },
  {
    href: "/advanced/scoring",
    label: "Scoring",
    matches: (p) => p.startsWith("/advanced/scoring"),
  },
  {
    href: "/advanced/agents",
    label: "Agents",
    matches: (p) => p.startsWith("/advanced/agents"),
  },
  {
    href: "/advanced/flows",
    label: "Flows",
    matches: (p) => p.startsWith("/advanced/flows"),
  },
] as const;

export default function AdvancedLayout({
  children,
}: Readonly<{ children: ReactNode }>) {
  const pathname = usePathname() ?? "";
  const router = useRouter();
  // MT-330: server-trusted gate — admin or bust. Wait for the
  // /auth/me probe to settle before deciding so a redirected
  // visitor doesn't flash the Advanced rail during initial load.
  const { isLoading } = useCurrentUser();
  const isAdmin = useEntitlement("admin");

  useEffect(() => {
    if (isLoading) return;
    if (!isAdmin) router.replace("/");
  }, [isAdmin, isLoading, router]);

  if (isLoading || !isAdmin) return null;

  return (
    <div className="flex flex-col gap-4 md:flex-row md:gap-6">
      <nav
        aria-label="Advanced sections"
        className={cn(
          "flex shrink-0 gap-1 overflow-x-auto border-b border-border pb-1",
          "md:flex-col md:gap-0 md:overflow-visible md:border-b-0",
          "md:border-r md:pb-0 md:pr-4 md:w-44",
        )}
      >
        {NAV.map((item) => {
          const active = item.matches(pathname);
          return (
            <Link
              key={item.href}
              href={item.href}
              aria-current={active ? "page" : undefined}
              className={cn(
                "rounded px-3 py-2 text-sm transition-colors",
                "hover:bg-accent hover:text-foreground",
                active
                  ? "bg-accent font-medium text-foreground"
                  : "text-muted-foreground",
              )}
            >
              {item.label}
            </Link>
          );
        })}
      </nav>
      <section className="min-w-0 flex-1">{children}</section>
    </div>
  );
}
