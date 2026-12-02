/* Client wrapper that mounts the global nav-shortcuts hook.
 *
 * The `(main)` layout itself is a server component; putting the hook in a
 * dedicated client island keeps the shell renderable on the server while
 * still wiring `g <letter>`, Alt+1..9 and `.` on every authenticated page.
 * Also seeds the ShortcutBar with a couple of always-available hints so the
 * strip stays visible across every route even before a page registers its
 * own entries. */
"use client";

import { useMemo } from "react";

import { useGlobalNavShortcuts } from "@/hooks/use-global-nav-shortcuts";
import { usePageShortcuts, type PageShortcut } from "@/hooks/use-page-shortcuts";

const GLOBAL_HINTS: readonly PageShortcut[] = [
  { keys: "g", label: "Go to…", scope: "global" },
  { keys: ".", label: "Search", scope: "global" },
  { keys: "?", label: "Shortcuts", scope: "global" },
] as const;

export function MainShortcuts() {
  useGlobalNavShortcuts();
  // Reuse the same array identity across renders so the registry doesn't
  // churn its subscribers on every layout re-render.
  const hints = useMemo(() => GLOBAL_HINTS, []);
  usePageShortcuts(hints);
  return null;
}
