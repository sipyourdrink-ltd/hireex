/* MT-319 — Discreet "see the math" upsell chip for Nerd Pack.
 *
 * A 24×24 outlined Sparkles button surfaced beside the score
 * tagline (drawer) or under the tier-ring hover summary. Renders
 * nothing for users who already hold the entitlement OR who
 * dismissed it within the last 7 days (``localStorage`` key
 * ``hireex.nerd_pack.pestered_at``).
 *
 * Click opens a tiny popover with two options:
 *   - "Add Nerd Pack — $1.99/mo" (primary, fires upgrade_click)
 *   - "Maybe later" (ghost, sets the 7-day dismissal stamp)
 *
 * The popover content is intentionally string-light: the chip is a
 * commercial nudge, not a sales surface, and the price + link send
 * the user to the public /pricing surface where the Nerd Pack row
 * lives next to the Plus / Pro tiers.
 *
 * MT-925: routes to ``/pricing?addon=nerd-pack&from=nerd_chip&source=<…>``
 * (matching ``NerdPackGate``) so the largest Free cohort is no
 * longer stranded on /account where the addon button is hidden.
 * Free users land on /pricing where they can upgrade to Plus / Pro
 * and add the Nerd Pack in one funnel. SPA navigation via
 * ``next/navigation`` ``useRouter`` so the analytics ride along.
 */
"use client";

import * as React from "react";
import { Sparkles } from "lucide-react";
import { useRouter } from "next/navigation";

import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";
import { useEntitlement } from "@/lib/entitlements";
import { track } from "@/lib/analytics";

const PESTERED_KEY = "hireex.nerd_pack.pestered_at";
const SEVEN_DAYS_MS = 7 * 24 * 60 * 60 * 1_000;

export type NerdPackChipSource = "drawer" | "ring_hover" | "badge_hover";

export interface NerdPackChipProps {
  /** Where the chip is mounted — emitted with ``upgrade_click`` so the
   *  funnel can split conversion by surface. */
  source: NerdPackChipSource;
  className?: string;
  /** Optional override for the default tooltip text. */
  tooltip?: string;
}

/** Read the dismissal timestamp from localStorage. SSR-safe. */
function readPesteredAt(): number {
  if (typeof window === "undefined") return 0;
  try {
    const raw = window.localStorage.getItem(PESTERED_KEY);
    if (!raw) return 0;
    const parsed = Number(raw);
    return Number.isFinite(parsed) ? parsed : 0;
  } catch {
    return 0;
  }
}

/** Render the upsell chip when the user lacks ``nerd_pack`` AND has
 *  not dismissed within the last 7 days. */
export function NerdPackChip({
  source,
  className,
  tooltip = "See the 5-axis breakdown — Nerd Pack add-on, $1.99/mo.",
}: NerdPackChipProps): React.ReactElement | null {
  const hasNerdPack = useEntitlement("nerd_pack");
  const router = useRouter();
  const [open, setOpen] = React.useState(false);
  // Resolve once on mount — re-reading on every render is unnecessary
  // because the chip mounts/dismisses on a coarse timescale.
  const [snoozed, setSnoozed] = React.useState<boolean>(() => {
    if (typeof window === "undefined") return true; // SSR: hide
    const last = readPesteredAt();
    return Date.now() - last < SEVEN_DAYS_MS;
  });

  // Re-evaluate the snooze on mount in case localStorage changed in
  // another tab. We only flip from snoozed→visible (never the other
  // way) so the chip can't pop up unexpectedly.
  React.useEffect(() => {
    if (typeof window === "undefined") return;
    const last = readPesteredAt();
    setSnoozed(Date.now() - last < SEVEN_DAYS_MS);
  }, []);

  if (hasNerdPack || snoozed) return null;

  const handlePrimary = () => {
    // MT-925: chip sells the Nerd Pack add-on, not Plus. Track the
    // accurate ``targetPlan`` and emit ``source`` so funnel splits by
    // chip mount (drawer / ring_hover / badge_hover).
    track({
      name: "upgrade_click",
      props: { from: "nerd_chip", targetPlan: "nerd_pack", source },
    });
    setOpen(false);
    // /pricing is the canonical surface for the addon (NerdPackRow
    // lives next to Plus / Pro). SPA navigation via next/navigation so
    // analytics fire and the page transition isn't a hard reload.
    router.push(
      `/pricing?addon=nerd-pack&from=nerd_chip&source=${encodeURIComponent(source)}`,
    );
  };

  const handleSnooze = () => {
    if (typeof window !== "undefined") {
      try {
        window.localStorage.setItem(PESTERED_KEY, String(Date.now()));
      } catch {
        /* quota exceeded — ignore */
      }
    }
    setSnoozed(true);
    setOpen(false);
  };

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label="See the math (Nerd Pack add-on, $1.99/mo)"
          title={tooltip}
          data-testid="nerd-pack-chip"
          className={cn(
            "inline-flex size-6 items-center justify-center rounded-full border border-border",
            "text-muted-foreground transition hover:border-foreground/30 hover:text-foreground",
            "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
            className,
          )}
        >
          <Sparkles className="size-3.5" aria-hidden />
        </button>
      </PopoverTrigger>
      <PopoverContent side="bottom" align="end" className="w-72 space-y-3 p-3">
        <p className="text-sm leading-snug">
          Want to see WHY we said this is a match? Nerd Pack shows the
          5-axis breakdown and the raw signal numbers.
        </p>
        <div className="flex flex-col gap-2">
          <Button
            size="sm"
            onClick={handlePrimary}
            data-source={source}
            className="w-full"
          >
            Add Nerd Pack — $1.99/mo
          </Button>
          <Button
            size="sm"
            variant="ghost"
            onClick={handleSnooze}
            className="w-full"
          >
            Maybe later
          </Button>
        </div>
        <p className="text-[10px] uppercase tracking-[0.1em] text-muted-foreground">
          We won&apos;t bring this up again for 7 days.
        </p>
      </PopoverContent>
    </Popover>
  );
}

export default NerdPackChip;
