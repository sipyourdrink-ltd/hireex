"use client";

import { useEffect, useMemo, useState } from "react";

import { AppShell, type AccountStatus } from "@/components/app-shell";
import {
  navigationFor,
  type Role,
  type ShellUser,
} from "@/components/navigation";
import { API_BASE } from "@/lib/api-base";

type AccountState = {
  user: ShellUser | null;
  status: AccountStatus;
};

const INITIAL_ACCOUNT: AccountState = { user: null, status: "loading" };
const ACCOUNT_TIMEOUT_MS = 8_000;

export default function Home() {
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
        setAccount({ user: { role: role as Role }, status: "ready" });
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

  const items = useMemo(() => navigationFor(account.user), [account.user]);
  const available = items.filter((item) => item.available);
  const pending = items.filter((item) => !item.available);
  const roleLabel =
    account.user?.role === "owner"
      ? "Owner · Administrator"
      : account.user?.role === "member"
        ? "Member"
        : account.status === "loading"
          ? "Loading the local account"
          : "Account role unavailable";

  return (
    <AppShell
      locale="en"
      user={account.user}
      accountStatus={account.status}
      currentPath="/"
    >
      <section className="shell-page" aria-labelledby="today-heading">
        <div>
          <h1 id="today-heading">Today</h1>
          <p className="shell-lede">
            This build contains the application shell. The navigation shows every canonical
            destination, and the ones that do not render a screen yet are disabled with the
            reason instead of pretending to work.
          </p>
        </div>

        <div className="shell-panel">
          <h2>Shell status</h2>
          <dl className="shell-facts">
            <div>
              <dt>Local account</dt>
              <dd>{roleLabel}</dd>
            </div>
            <div>
              <dt>Available destinations</dt>
              <dd>
                {available.length} of {items.length}
              </dd>
            </div>
            <div>
              <dt>Readiness</dt>
              <dd>Shown in the header from the API readiness endpoint</dd>
            </div>
          </dl>
        </div>

        <div className="shell-panel">
          <h2>Not built yet</h2>
          <p className="shell-lede">
            These destinations stay visible so the shape of the product is clear, but
            selecting them does nothing and says why.
          </p>
          <ul className="shell-pending">
            {pending.map((item) => (
              <li key={item.id}>
                <strong>{item.label}</strong> — {item.unavailableReason}
              </li>
            ))}
          </ul>
        </div>
      </section>
    </AppShell>
  );
}
