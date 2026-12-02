/* Sign-out button. POSTs /api/auth/logout (which proxies the backend),
 * scrubs the local query cache, and bounces to /login. The hook owns
 * the failure path (cache cleared even on backend error) so the
 * button only worries about its in-flight UI state. */
"use client";

import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { useSignOut } from "@/lib/auth";

export function SignOutButton() {
  const signOut = useSignOut();
  const [busy, setBusy] = useState(false);

  async function onClick() {
    if (busy) return;
    setBusy(true);
    try {
      await signOut();
    } catch {
      toast.error("Sign out failed — try again.");
      setBusy(false);
    }
  }

  return (
    <Button
      variant="outline"
      size="sm"
      onClick={onClick}
      disabled={busy}
      aria-label="Sign out of HireEx"
      data-umami-event="click-signout"
      data-umami-event-source="account"
    >
      {busy ? "Signing out…" : "Sign out"}
    </Button>
  );
}
