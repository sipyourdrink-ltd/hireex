/* MT-567 — cost-receipt toast (GROWTH).
 *
 * Surfaces the rolling 30-day "model spend HireEx funded for you"
 * delta on /score completion. Once per day per user max — gated via
 * localStorage so the toast feels like a perk reveal, not a nag.
 *
 * Backend exposes ``model_spend_subsidised_cents`` on ``GET /wallet``
 * (sum of cost_cents_actual - cost_cents_charged over trailing 30d).
 * Positive ⇒ HireEx absorbed an OR rack-rate spike (frame as savings);
 * zero/negative ⇒ user paid below OR cost (frame as plan-funded value
 * — same psychology, different copy).
 *
 * The toast renders via Sonner (already initialised at the layout root
 * by other surfaces). ``useEffect`` fires once on mount per session;
 * the localStorage key is namespaced per user_id to keep multi-account
 * sessions isolated.
 */
"use client";

import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { toast } from "sonner";

import { useCurrentUser } from "@/lib/auth";

const STORAGE_KEY_PREFIX = "hireex.cost_receipt_seen_at:";
const DAILY_THROTTLE_MS = 24 * 60 * 60 * 1000;

interface WalletShape {
  model_spend_subsidised_cents?: number;
}

function readSubsidy(wallet: WalletShape | null | undefined): number {
  if (!wallet) return 0;
  return Math.max(0, Math.floor(wallet.model_spend_subsidised_cents ?? 0));
}

function shouldShow(userId: string | undefined): boolean {
  if (!userId || typeof window === "undefined") return false;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY_PREFIX + userId);
    if (!raw) return true;
    const lastSeen = Number.parseInt(raw, 10);
    if (Number.isNaN(lastSeen)) return true;
    return Date.now() - lastSeen >= DAILY_THROTTLE_MS;
  } catch {
    // Privacy mode / storage disabled — fall through to "show".
    return true;
  }
}

function markShown(userId: string): void {
  try {
    window.localStorage.setItem(
      STORAGE_KEY_PREFIX + userId,
      Date.now().toString(),
    );
  } catch {
    // Best-effort — if storage is unavailable the user just sees the
    // toast every page load, which is acceptable.
  }
}

function formatDollars(cents: number): string {
  return `$${(cents / 100).toFixed(2)}`;
}

async function fetchWalletSubsidy(): Promise<WalletShape | null> {
  const res = await fetch("/api/wallet", {
    method: "GET",
    cache: "no-store",
    credentials: "include",
  });
  if (!res.ok) return null;
  return (await res.json()) as WalletShape;
}

/**
 * Renders nothing visually; fires a one-shot Sonner toast on mount when
 * (a) the user has a positive 30-day subsidy delta AND (b) we have not
 * surfaced the toast for this user in the last 24 hours. Skips Free
 * users entirely (no plan-funded delta to claim).
 */
export function CostReceiptToast() {
  const { user } = useCurrentUser();
  const enabled =
    Boolean(user?.user_id) && (user?.plan_tier === "plus" || user?.plan_tier === "pro");

  const { data: wallet } = useQuery({
    queryKey: ["wallet", "subsidy"],
    queryFn: fetchWalletSubsidy,
    enabled,
    staleTime: DAILY_THROTTLE_MS,
  });

  useEffect(() => {
    if (!user?.user_id) return;
    const cents = readSubsidy(wallet ?? null);
    if (cents <= 0) return;
    if (!shouldShow(user.user_id)) return;
    toast.success(
      `Your ${user.plan_tier === "pro" ? "Pro" : "Plus"} plan funded ${formatDollars(
        cents,
      )} of model spend in the last 30 days.`,
      {
        description: "Real cost above plan price — covered, no extra charge.",
        duration: 7000,
      },
    );
    markShown(user.user_id);
  }, [user?.user_id, user?.plan_tier, wallet]);

  return null;
}
