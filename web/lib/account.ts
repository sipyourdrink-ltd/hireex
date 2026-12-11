"use client";

import { useEffect, useState } from "react";

import type { AccountStatus } from "@/components/app-shell";
import type { Role, ShellUser } from "@/components/navigation";
import { API_BASE } from "@/lib/api-base";

export type AccountState = {
  user: ShellUser | null;
  status: AccountStatus;
};

const INITIAL_ACCOUNT: AccountState = { user: null, status: "loading" };
const ACCOUNT_TIMEOUT_MS = 8_000;

/** Local owner or authenticated member, resolved from the account endpoint. */
export function useAccount(): AccountState {
  const [account, setAccount] = useState<AccountState>(INITIAL_ACCOUNT);

  useEffect(() => {
    const controller = new AbortController();
    let timedOut = false;
    const timeoutTimer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, ACCOUNT_TIMEOUT_MS);
    fetch(`${API_BASE}/account`, { cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(`account responded ${response.status}`);
        }
        const body: unknown = await response.json();
        const role = (body as { role?: unknown } | null)?.role;
        if (role !== "owner" && role !== "member") {
          throw new Error("account response has no role");
        }
        const id = (body as { id?: unknown }).id;
        setAccount({ user: { role: role as Role, ...(typeof id === "string" ? { id } : {}) }, status: "ready" });
      })
      .catch((error: unknown) => {
        const name = error instanceof Error ? error.name : "";
        if (!timedOut && name === "AbortError") {
          return;
        }
        setAccount({ user: null, status: "unavailable" });
      })
      .finally(() => clearTimeout(timeoutTimer));
    return () => {
      clearTimeout(timeoutTimer);
      controller.abort();
    };
  }, []);

  return account;
}
