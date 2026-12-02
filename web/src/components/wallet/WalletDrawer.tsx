// MT-16 — Wallet drawer.
//
// Renders the balance, recent calls, top-up presets ($5/$10/$25), and
// the "monthly credit refreshes in N days" countdown. Pulls the live
// state from `GET /wallet`; top-ups POST `/wallet/topup` to mint a
// Lemon Squeezy hosted-checkout URL the browser is redirected to.

"use client";

import * as React from "react";
import { useQuery } from "@tanstack/react-query";

import {
  Drawer,
  DrawerContent,
  DrawerDescription,
  DrawerFooter,
  DrawerHeader,
  DrawerTitle,
} from "@/components/ui/drawer";
import { Button } from "@/components/ui/button";
import { useCurrentUser } from "@/lib/auth";

// MT-25 Lever 3: presets raised to $10/$25/$50; $25 is the visual default.
// $5 minimum remains available via the custom-amount input.
const TOPUP_PRESETS: ReadonlyArray<{
  usd: number;
  label: string;
  isDefault?: boolean;
}> = [
  { usd: 10, label: "$10" },
  { usd: 25, label: "$25", isDefault: true },
  { usd: 50, label: "$50" },
];

interface RecentCall {
  id: number;
  model: string;
  cost_cents_charged: number;
  created_at: string;
}

interface WalletPayload {
  balance_cents: number;
  monthly_credit_cents: number;
  monthly_credit_resets_at: string | null;
  pro_taster_remaining: number | null;
  recent_calls: RecentCall[];
}

async function fetchWallet(): Promise<WalletPayload | null> {
  const res = await fetch("/api/wallet", {
    method: "GET",
    credentials: "include",
    cache: "no-store",
  });
  if (!res.ok) return null;
  return (await res.json()) as WalletPayload;
}

async function postTopup(amount_usd: number): Promise<string | null> {
  const res = await fetch("/api/wallet/topup", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ amount_usd }),
  });
  if (!res.ok) return null;
  const body = (await res.json()) as { checkout_url?: string };
  return body.checkout_url ?? null;
}

const formatDollars = (cents: number): string =>
  ((cents | 0) / 100).toFixed(2);

const formatRelative = (iso: string | null): string => {
  if (!iso) return "";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return "";
  const now = Date.now();
  const days = Math.max(0, Math.round((ts - now) / 86_400_000));
  if (days <= 0) return "today";
  if (days === 1) return "tomorrow";
  return `in ${days} days`;
};

export interface WalletDrawerProps {
  open: boolean;
  onOpenChange: (next: boolean) => void;
}

export function WalletDrawer({ open, onOpenChange }: WalletDrawerProps) {
  const { user } = useCurrentUser();
  const { data, isPending } = useQuery<WalletPayload | null>({
    queryKey: ["wallet", "v1"],
    queryFn: fetchWallet,
    enabled: open,
    staleTime: 5_000,
    refetchOnWindowFocus: false,
  });
  const [pending, setPending] = React.useState<number | null>(null);
  const [customAmt, setCustomAmt] = React.useState<string>("");

  const onTopup = React.useCallback(async (usd: number) => {
    setPending(usd);
    const url = await postTopup(usd);
    setPending(null);
    if (url) window.location.assign(url);
  }, []);

  const onCustomTopup = React.useCallback(() => {
    const usd = parseInt(customAmt, 10);
    if (!Number.isFinite(usd) || usd < 5 || usd > 100) return;
    void onTopup(usd);
  }, [customAmt, onTopup]);

  const balance = data?.balance_cents ?? user?.wallet_balance_cents ?? 0;
  const monthly =
    data?.monthly_credit_cents ?? user?.monthly_credit_cents ?? 0;
  const proRemaining =
    data?.pro_taster_remaining ?? user?.pro_taster_remaining ?? null;
  const resetIso = data?.monthly_credit_resets_at ?? null;

  return (
    <Drawer open={open} onOpenChange={onOpenChange} direction="right">
      <DrawerContent className="max-w-md">
        <DrawerHeader>
          <DrawerTitle>Wallet</DrawerTitle>
          <DrawerDescription>
            Balance + included monthly credit + recent calls.
          </DrawerDescription>
        </DrawerHeader>
        <div className="px-6 pb-4 text-sm">
          <div className="mb-4">
            <div className="text-2xl font-semibold">
              ${formatDollars(balance)}
              {monthly > 0 ? (
                <span className="ml-2 text-base text-muted-foreground">
                  + ${formatDollars(monthly)} monthly
                </span>
              ) : null}
            </div>
            {resetIso ? (
              <div className="text-xs text-muted-foreground">
                Monthly credit refreshes {formatRelative(resetIso)}.
              </div>
            ) : null}
            {proRemaining !== null ? (
              <div className="mt-2 text-xs text-muted-foreground">
                Pro tasters left this cycle: {proRemaining}
              </div>
            ) : null}
          </div>

          <div className="mb-6">
            <div className="mb-2 text-xs font-medium uppercase text-muted-foreground">
              Top up
            </div>
            {/* MT-25 Lever 3: $10/$25/$50 presets, $25 visually emphasised */}
            <div className="flex gap-2">
              {TOPUP_PRESETS.map((p) => (
                <Button
                  key={p.usd}
                  size="sm"
                  variant={p.isDefault ? "default" : "outline"}
                  disabled={pending !== null}
                  onClick={() => onTopup(p.usd)}
                >
                  {pending === p.usd ? "…" : p.label}
                </Button>
              ))}
            </div>
            <div className="mt-3 flex items-center gap-2">
              <input
                type="number"
                min={5}
                max={100}
                step={1}
                placeholder="Custom ($5–100)"
                value={customAmt}
                onChange={(e) => setCustomAmt(e.target.value)}
                className="w-32 rounded-md border border-border bg-background px-2 py-1 text-xs focus:outline-none focus:ring-1 focus:ring-ring"
                aria-label="Custom top-up amount in dollars"
              />
              <Button
                size="sm"
                variant="outline"
                disabled={pending !== null || customAmt === ""}
                onClick={onCustomTopup}
              >
                {pending !== null && !TOPUP_PRESETS.some((p) => p.usd === pending) ? "…" : "Top up"}
              </Button>
            </div>
          </div>

          <div>
            <div className="mb-2 text-xs font-medium uppercase text-muted-foreground">
              Recent calls
            </div>
            {isPending ? (
              <div className="text-xs text-muted-foreground">Loading…</div>
            ) : (data?.recent_calls.length ?? 0) === 0 ? (
              <div className="text-xs text-muted-foreground">
                No calls yet.
              </div>
            ) : (
              <ul className="space-y-1 text-xs">
                {data!.recent_calls.map((row) => (
                  <li
                    key={row.id}
                    className="flex justify-between border-b border-border/50 pb-1"
                  >
                    <span className="truncate">{row.model}</span>
                    <span className="text-muted-foreground">
                      {row.cost_cents_charged}¢
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
        <DrawerFooter />
      </DrawerContent>
    </Drawer>
  );
}
