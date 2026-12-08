"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";

import { AppShell } from "@/components/app-shell";
import { navigationFor } from "@/components/navigation";
import { localePath, t, type Locale } from "@/i18n";
import { useAccount } from "@/lib/account";
import { getOnboardingStatus, type OnboardingStatus } from "@/lib/onboarding";

type Landing = "loading" | "redirecting" | "error" | "today";

export default function Home({ locale }: { locale: Locale }) {
  const router = useRouter();
  const account = useAccount();
  const [landing, setLanding] = useState<Landing>("loading");
  const [status, setStatus] = useState<OnboardingStatus | null>(null);
  const [retryToken, setRetryToken] = useState(0);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    getOnboardingStatus(controller.signal)
      .then((next) => {
        if (cancelled) {
          return;
        }
        setStatus(next);
        if (next.needs_onboarding) {
          setLanding("redirecting");
          router.replace(localePath(locale, "/onboarding"));
          return;
        }
        setLanding("today");
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return;
        }
        const name = error instanceof Error ? error.name : "";
        if (name === "AbortError") {
          return;
        }
        setLanding("error");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [locale, retryToken, router]);

  const items = useMemo(() => navigationFor(account.user), [account.user]);
  const setupHref = localePath(locale, "/onboarding");
  const sample = status?.sample_data === true;

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, "/")}
    >
      <section className="shell-page" aria-labelledby="today-heading">
        <div>
          <h1 id="today-heading">{t(locale, "home.title")}</h1>
          <p className="shell-lede">{t(locale, "home.todayLede")}</p>
        </div>

        {landing === "loading" || landing === "redirecting" ? (
          <p className="shell-panel" role="status" aria-busy="true">
            {landing === "redirecting"
              ? t(locale, "home.redirecting")
              : t(locale, "home.loading")}
          </p>
        ) : null}

        {landing === "error" ? (
          <div className="shell-panel error" data-testid="landing-error" role="alert">
            <h2>{t(locale, "home.landingErrorHeading")}</h2>
            <p>{t(locale, "home.landingErrorBody")}</p>
            <button
              type="button"
              className="control"
              onClick={() => {
                setLanding("loading");
                setRetryToken((value) => value + 1);
              }}
            >
              {t(locale, "home.retry")}
            </button>
          </div>
        ) : null}

        {landing === "today" ? (
          <div className="today-queue" data-testid="today-queue">
            <section aria-labelledby="queue-heading">
              <h2 id="queue-heading">{t(locale, "home.queueHeading")}</h2>
              <p className="shell-lede">{t(locale, "home.queueLede")}</p>
              {sample ? (
                <>
                  <article className="today-card today-card--sample" data-testid="sample-job">
                    <p className="today-badge">{t(locale, "home.sampleBadge")}</p>
                    <h3>{t(locale, "home.sampleItemTitle")}</h3>
                    <p>{t(locale, "home.sampleItemBody")}</p>
                  </article>
                  <p className="onboarding-hint">{t(locale, "home.sampleQueueNote")}</p>
                </>
              ) : (
                <p className="empty-state" data-testid="today-empty">
                  <strong>{t(locale, "home.emptyQueueTitle")}</strong>{" "}
                  {t(locale, "home.emptyQueueBody")}
                </p>
              )}
            </section>

            <section className="shell-panel" data-testid="next-action">
              <h2>{t(locale, "home.nextActionHeading")}</h2>
              <p>
                {sample
                  ? t(locale, "home.sampleNextAction")
                  : t(locale, "home.emptyNextAction")}
              </p>
              <Link className="control" href={setupHref}>
                {sample
                  ? t(locale, "home.sampleNextCta")
                  : t(locale, "home.emptyNextCta")}
              </Link>
            </section>
          </div>
        ) : null}

        <div className="shell-panel">
          <h2>{t(locale, "home.statusHeading")}</h2>
          <dl className="shell-facts">
            <div>
              <dt>{t(locale, "home.localAccount")}</dt>
              <dd>
                {account.user?.role === "owner"
                  ? t(locale, "account.owner")
                  : account.user?.role === "member"
                    ? t(locale, "account.member")
                    : account.status === "loading"
                      ? t(locale, "home.accountLoading")
                      : t(locale, "home.accountUnavailable")}
              </dd>
            </div>
            <div>
              <dt>{t(locale, "home.availableDestinations")}</dt>
              <dd>
                {t(locale, "home.destinationsRatio", {
                  available: items.filter((item) => item.available).length,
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
      </section>
    </AppShell>
  );
}
