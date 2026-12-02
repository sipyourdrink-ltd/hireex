/* MT-927 — Referral card on /account.
 *
 * Single-card surface that surfaces the user's invite slug + the
 * 3-of-N qualified-count progress pill. The CTA copies the URL to the
 * clipboard; the operator iterates copy + share targets in a follow-up
 * once the v0 conversion data is in.
 *
 * Renders nothing while the API is loading or the campaign is gated
 * off (the GET returns 404 on a disabled feature flag — we treat that
 * as "render nothing" so the surface stays invisible until the
 * operator flips the toggle from /admin/growth).
 */
"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

type ReferralStatus = {
  invite_code: string;
  qualified_count: number;
  threshold: number;
  invitee_wallet_cents: number;
};

async function fetchReferralStatus(): Promise<ReferralStatus | null> {
  const res = await fetch("/api/billing/referral", {
    method: "GET",
    credentials: "include",
  });
  if (!res.ok) {
    // 401 (anon) / 404 (campaign gated off) / 5xx — render nothing.
    return null;
  }
  return (await res.json()) as ReferralStatus;
}

export function ReferralCard() {
  const { data, isLoading } = useQuery({
    queryKey: ["billing", "referral"],
    queryFn: fetchReferralStatus,
    // Cheap cache; share progress only changes on cron-driven qualifies.
    staleTime: 60_000,
  });

  const [copied, setCopied] = useState(false);

  if (isLoading || !data) {
    return null;
  }

  const inviteUrl = `${
    typeof window !== "undefined" ? window.location.origin : ""
  }/invite/${data.invite_code}`;
  const qualified = Math.min(data.qualified_count, data.threshold);

  async function copyInvite() {
    if (typeof navigator === "undefined" || !navigator.clipboard) return;
    await navigator.clipboard.writeText(inviteUrl);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  }

  return (
    <Card className="gap-0 p-0">
      <CardHeader className="pt-6">
        <CardTitle>Invite friends, get a free month</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-4 py-4">
        <p className="text-sm text-muted-foreground">
          Share your link. When 3 friends sign up and upload a résumé, you get
          a month of Plus free.
        </p>
        <div className="flex items-center justify-between gap-3 rounded-md border border-border bg-muted px-3 py-2">
          <span
            className="truncate font-mono text-xs text-foreground"
            aria-label="Your invite URL"
          >
            {inviteUrl}
          </span>
          <button
            type="button"
            onClick={copyInvite}
            className="inline-flex h-8 shrink-0 items-center justify-center rounded-md border border-border bg-background px-2.5 text-xs font-medium hover:bg-muted-foreground/10"
            aria-label="Copy invite link"
          >
            {copied ? "Copied" : "Copy"}
          </button>
        </div>
        <div className="flex items-center justify-between text-sm">
          <span className="text-muted-foreground">Progress</span>
          <span
            className="inline-flex items-center rounded-full border border-border bg-muted px-2.5 py-0.5 text-xs font-medium text-foreground"
            aria-label={`${qualified} of ${data.threshold} qualified referrals`}
          >
            {qualified}/{data.threshold}
          </span>
        </div>
      </CardContent>
    </Card>
  );
}
