// MT-16 — Wallet header pill.
//
// Single-line "$2.34 + $5.00 monthly" affordance in the app shell.
// Reads `wallet_balance_cents` and `monthly_credit_cents` from the
// session probe (MT-08 already shipped the per-request session payload
// — this surface only widens the type via `web/src/lib/auth.ts`).
//
// Click opens the WalletDrawer; the pill itself is a dumb readout.

"use client";

import * as React from "react";

import { useCurrentUser } from "@/lib/auth";
import { cn } from "@/lib/utils";

import { WalletDrawer } from "./WalletDrawer";

const formatDollars = (cents: number): string => {
  const usd = (cents | 0) / 100;
  return usd.toFixed(2);
};

export interface WalletPillProps {
  className?: string;
}

/**
 * Header strip showing the user's wallet balance + included monthly
 * credit. Renders nothing while the session probe is in-flight (the
 * skeleton flash is intentional — the pill is a non-critical surface).
 */
export function WalletPill({ className }: WalletPillProps) {
  const { user, isLoading } = useCurrentUser();
  const [open, setOpen] = React.useState(false);

  if (isLoading || !user) return null;

  const balance = user.wallet_balance_cents ?? 0;
  const monthly = user.monthly_credit_cents ?? 0;

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className={cn(
          "inline-flex items-center gap-1 rounded-full border",
          "border-border bg-background px-3 py-1 text-xs font-medium",
          "text-foreground hover:bg-accent",
          "focus-visible:outline-none focus-visible:ring-2",
          "focus-visible:ring-ring",
          className,
        )}
        aria-label="Open wallet"
      >
        <span>${formatDollars(balance)}</span>
        {monthly > 0 ? (
          <span className="text-muted-foreground">
            + ${formatDollars(monthly)} monthly
          </span>
        ) : null}
      </button>
      <WalletDrawer open={open} onOpenChange={setOpen} />
    </>
  );
}
