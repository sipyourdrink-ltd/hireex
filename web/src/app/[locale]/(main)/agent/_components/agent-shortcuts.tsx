/* Agent-scoped keyboard shortcuts (client island).
 *
 *  Mounted from `/agent/layout.tsx` so every sub-route inherits the
 *  behaviour without each page having to wire it up. Currently handles:
 *    - `h` → fire a Hunt-now session against the backend. Guarded
 *      against editable targets + modifier keys. Yields to the
 *      `/agent/controls` page-level handler so that page can forward
 *      its current form state as budget overrides.
 *
 *  Shortcut metadata is also pushed through `usePageShortcuts` so the
 *  bottom ShortcutBar surfaces the hint while the user is on /agent.
 *  The global `?` shortcuts-help dialog always lists the binding via
 *  its "Agent" section; the inline `<HuntShortcutHint>` helper below
 *  renders a discreet `?` popover callers can drop into page headers. */
"use client";

import * as Popover from "@radix-ui/react-popover";
import { useQueryClient } from "@tanstack/react-query";
import { HelpCircle } from "lucide-react";
import { usePathname } from "next/navigation";
import { useEffect, useMemo } from "react";
import { toast } from "sonner";

import { AGENT_STATUS_QUERY_KEY } from "@/hooks/agent/useAgentStatus";
import { usePageShortcuts } from "@/hooks/use-page-shortcuts";
import { startAgent } from "@/lib/agent/api";
import { SHORTCUT_HINTS } from "@/lib/agent-ui-strings";
import type { AgentStatus } from "@/lib/agent/types";
import { cn } from "@/lib/utils";

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  if (target.isContentEditable) return true;
  return false;
}

export function AgentShortcuts() {
  const qc = useQueryClient();
  const pathname = usePathname() ?? "";

  const entries = useMemo(
    () => [
      {
        keys: SHORTCUT_HINTS.huntNowKey,
        label: SHORTCUT_HINTS.huntNow,
        scope: "agent",
      },
    ],
    [],
  );
  usePageShortcuts(entries);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey)
        return;
      if (event.key !== "h" && event.key !== "H") return;
      if (isEditableTarget(event.target)) return;

      // Controls page owns its own `h` binding (it forwards the
      // current form state as budget overrides). Yield so we don't
      // double-fire a hunt.
      if (pathname.startsWith("/agent/controls")) return;

      // Bail if the agent is already running — no double-start. Read
      // straight from the cache so we don't need to subscribe and thus
      // re-bind the listener on every status poll.
      const cached = qc.getQueryData<AgentStatus>(AGENT_STATUS_QUERY_KEY);
      if (cached?.running) {
        toast.info("Agent already running");
        return;
      }

      event.preventDefault();
      startAgent("session")
        .then((resp) => {
          toast.success(`Hunt started (run ${resp.run_id.slice(0, 8)})`);
          qc.invalidateQueries({ queryKey: AGENT_STATUS_QUERY_KEY });
        })
        .catch((err) =>
          toast.error(err instanceof Error ? err.message : "Hunt failed"),
        );
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [qc, pathname]);

  return null;
}

/** Discreet `?` popover surfaced next to the "Discovery agent" header;
 *  documents the `h` shortcut without opening the full shortcuts-help
 *  dialog. Accessibility: the trigger is a real button with an
 *  aria-label, and the panel content reads naturally. */
export function HuntShortcutHint({ className }: { className?: string }) {
  return (
    <Popover.Root>
      <Popover.Trigger asChild>
        <button
          type="button"
          aria-label={`Keyboard shortcut: press ${SHORTCUT_HINTS.huntNowKey} for ${SHORTCUT_HINTS.huntNow}`}
          title={`Keyboard shortcut: ${SHORTCUT_HINTS.huntNowKey}`}
          className={cn(
            "inline-flex size-6 shrink-0 items-center justify-center rounded-full border border-border text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
            className,
          )}
        >
          <HelpCircle className="size-3.5" />
        </button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content
          sideOffset={6}
          align="start"
          className={cn(
            "z-50 w-64 rounded-md border border-border bg-popover p-3 text-popover-foreground shadow-md outline-none",
            "data-[state=open]:animate-in data-[state=closed]:animate-out",
            "data-[state=open]:fade-in-0 data-[state=closed]:fade-out-0",
          )}
        >
          <p className="text-xs font-medium">Keyboard shortcut</p>
          <p className="mt-1 flex items-center gap-2 text-xs text-muted-foreground">
            <kbd className="inline-flex h-5 min-w-5 items-center justify-center rounded border border-border bg-muted px-1.5 font-mono text-[11px] text-foreground">
              {SHORTCUT_HINTS.huntNowKey}
            </kbd>
            <span>→ {SHORTCUT_HINTS.huntNow}</span>
          </p>
          <p className="mt-2 text-[11px] text-muted-foreground">
            Fires a one-off hunt immediately. Works on any /agent page
            when you&apos;re not typing into a field.
          </p>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}
