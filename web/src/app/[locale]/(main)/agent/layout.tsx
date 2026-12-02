/* `/agent` shell with horizontal sub-nav.
 *
 *  Sub-routes mirror the seven blueprint sections (Overview, Controls,
 *  Companies, Signals, Queries, Probes, Logs). The sub-nav is rendered
 *  client-side because we use `usePathname` to drive the active state.
 *
 *  `AgentShortcuts` is a client island that wires the `h` keyboard
 *  binding for every /agent sub-route and publishes the hint to the
 *  global ShortcutBar + `?` popover.
 *
 *  MT-51: layer-level Nerd Pack gate covers every /agent/* sub-route in
 *  one shot — admins bypass automatically; regular users see the
 *  upsell screen. */
"use client";

import type { ReactNode } from "react";

import { AgentSubNav } from "@/app/[locale]/(main)/agent/_components/agent-sub-nav";
import {
  AgentShortcuts,
  HuntShortcutHint,
} from "@/app/[locale]/(main)/agent/_components/agent-shortcuts";
import { NerdPackGate } from "@/components/upsell/nerd-pack-gate";

export default function AgentLayout({
  children,
}: Readonly<{ children: ReactNode }>) {
  return (
    <NerdPackGate surface="Agent">
      <div className="flex flex-col gap-4">
        <AgentShortcuts />
        <header className="flex flex-col gap-1">
          <div className="flex items-center gap-2">
            <h1 className="text-base font-semibold break-words sm:text-lg">
              Discovery agent
            </h1>
            <HuntShortcutHint />
          </div>
          <p className="text-xs text-muted-foreground break-words">
            Autonomous job-discovery pipeline. Inspect lifecycle, queue, signals,
            queries, probes, and the live audit log.
          </p>
        </header>
        <AgentSubNav />
        <section>{children}</section>
      </div>
    </NerdPackGate>
  );
}
