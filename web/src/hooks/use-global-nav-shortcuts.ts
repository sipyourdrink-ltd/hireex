/* Global navigation shortcuts (vim-style + rapid nav).
 *
 * Binds three classes of global keystrokes, all skipped when focus is inside
 * an input/textarea/contenteditable host:
 *
 *   • `g <letter>` chord — vim-style jump. After `g` is pressed, a ≤1s window
 *     accepts a destination letter. ESC (or any other key) cancels.
 *   • Alt+1..9 — jump to the Nth entry in `SIDEBAR_NAV_ORDER`.
 *   • `.` — broadcast a `hireex:focus-search` CustomEvent. Pages with a
 *     primary search input subscribe via `window.addEventListener`.
 *
 * Routes live in constants exported below so the ShortcutsHelpDialog can
 * render them without duplicating the mapping. */
"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef } from "react";

/** CustomEvent name broadcast by the `.` shortcut. Pages should add a
 *  window-level listener, then call `focus()` on their primary input. */
export const FOCUS_SEARCH_EVENT = "hireex:focus-search";

/** `g <letter>` → pathname. Tuples preserve insertion order for help dialog. */
export const GOTO_SHORTCUTS: ReadonlyArray<readonly [letter: string, href: string, label: string]> = [
  ["j", "/", "Jobs"],
  ["s", "/skipped", "Skipped"],
  ["a", "/applied", "Applied"],
  ["r", "/rejected", "Rejected"],
  ["x", "/archived", "Archived"],
  ["n", "/ingest", "Ingest"],
  ["c", "/score", "Score"],
  [",", "/settings", "Settings"],
] as const;

/** Alt+1..9 → pathname, ordered to match the sidebar `NAV` constant in
 *  `src/components/sidebar/app-sidebar.tsx`. Updating one without the other
 *  will drift the rapid-nav mapping from the visible UI. */
export const SIDEBAR_NAV_ORDER: ReadonlyArray<readonly [href: string, label: string]> = [
  ["/", "Jobs"],
  ["/ingest", "Ingest"],
  ["/score", "Score"],
  ["/applied", "Applied"],
  ["/skipped", "Skipped"],
  ["/rejected", "Rejected"],
  ["/archived", "Archived"],
  ["/settings", "Settings"],
] as const;

/** Pre-built lookup for O(1) dispatch inside the keydown handler. */
const GOTO_MAP = new Map<string, string>(GOTO_SHORTCUTS.map(([l, href]) => [l, href]));

/** True when the keyboard event originated from an input-like element. */
function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  if (target.isContentEditable) return true;
  return false;
}

/** How long the `g` prefix stays armed before auto-cancelling (ms). */
const CHORD_TIMEOUT_MS = 1000;

/** Wires the global `g <letter>`, Alt+1..9 and `.` shortcuts. */
export function useGlobalNavShortcuts(): void {
  const router = useRouter();
  const gArmedRef = useRef(false);
  const gTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    const clearChord = () => {
      gArmedRef.current = false;
      if (gTimerRef.current) {
        clearTimeout(gTimerRef.current);
        gTimerRef.current = null;
      }
    };

    const handler = (event: KeyboardEvent) => {
      if (isEditableTarget(event.target)) return;

      // Alt+1..9 — rapid sidebar nav. Handled before the chord logic so an
      // Alt chord doesn't burn a pending `g` prefix.
      if (event.altKey && !event.metaKey && !event.ctrlKey && !event.shiftKey) {
        const digit = Number(event.key);
        if (Number.isInteger(digit) && digit >= 1 && digit <= 9) {
          const entry = SIDEBAR_NAV_ORDER[digit - 1];
          if (entry) {
            event.preventDefault();
            router.push(entry[0]);
          }
          return;
        }
      }

      // Ignore any key that still carries a modifier — those belong to other
      // handlers (⌘B, ⌘K, ?).
      if (event.metaKey || event.ctrlKey || event.altKey) return;

      // Second half of the `g <letter>` chord.
      if (gArmedRef.current) {
        const letter = event.key.toLowerCase();
        clearChord();
        const href = GOTO_MAP.get(letter);
        if (href) {
          event.preventDefault();
          router.push(href);
        }
        return;
      }

      // `.` — focus the page's primary search input.
      if (event.key === ".") {
        event.preventDefault();
        window.dispatchEvent(new CustomEvent(FOCUS_SEARCH_EVENT));
        return;
      }

      // Arm the `g` prefix.
      if (event.key === "g" || event.key === "G") {
        event.preventDefault();
        gArmedRef.current = true;
        gTimerRef.current = setTimeout(clearChord, CHORD_TIMEOUT_MS);
      }
    };

    document.addEventListener("keydown", handler);
    return () => {
      document.removeEventListener("keydown", handler);
      clearChord();
    };
  }, [router]);
}
