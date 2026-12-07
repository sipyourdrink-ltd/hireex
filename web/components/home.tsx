"use client";

import { useEffect, useMemo, useState } from "react";

import { AppShell, type AccountStatus } from "@/components/app-shell";
import {
  navigationFor,
  type Role,
  type ShellUser,
} from "@/components/navigation";
import { t, type Locale } from "@/i18n";
import { API_BASE } from "@/lib/api-base";

type AccountState = {
  user: ShellUser | null;
  status: AccountStatus;
};

const INITIAL_ACCOUNT: AccountState = { user: null, status: "loading" };
const ACCOUNT_TIMEOUT_MS = 8_000;

export default function Home({ locale }: { locale: Locale }) {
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
  const accountMessage =
    account.user?.role === "owner"
      ? t(locale, "account.owner")
      : account.user?.role === "member"
        ? t(locale, "account.member")
        : account.status === "loading"
          ? t(locale, "home.accountLoading")
          : t(locale, "home.accountUnavailable");

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={locale === "en" ? "/" : `/${locale}`}
    >
      <section className="shell-page" aria-labelledby="today-heading">
        <div>
          <h1 id="today-heading">{t(locale, "home.title")}</h1>
          <p className="shell-lede">{t(locale, "home.lede")}</p>
        </div>

        <div className="shell-panel">
          <h2>{t(locale, "home.statusHeading")}</h2>
          <dl className="shell-facts">
            <div>
              <dt>{t(locale, "home.localAccount")}</dt>
              <dd>{accountMessage}</dd>
            </div>
            <div>
              <dt>{t(locale, "home.availableDestinations")}</dt>
              <dd>
                {t(locale, "home.destinationsRatio", {
                  available: available.length,
                  total: items.length,
                })}
              </dd>
            </div>
            <div>
              <dt>{t(locale, "home.readiness")}</dt>
              <dd>{t(locale, "home.readinessValue")}</dd>
            </div>
          </dl>
        </div>

        <div className="shell-panel">
          <h2>{t(locale, "home.pendingHeading")}</h2>
          <p className="shell-lede">{t(locale, "home.pendingLede")}</p>
          <p className="shell-pending-summary">
            {t(locale, "home.pendingCount", { count: pending.length })}
          </p>
          <ul className="shell-pending">
            {pending.map((item) => (
              <li key={item.id}>
                <strong>{t(locale, item.labelKey)}</strong> —{" "}
                {t(locale, item.reasonKey ?? "nav.unavailable")}
              </li>
            ))}
          </ul>
        </div>
      </section>
    </AppShell>
  );
}
