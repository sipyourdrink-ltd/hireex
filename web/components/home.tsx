"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowRight, BriefcaseBusiness, CircleAlert, RefreshCw } from "lucide-react";

import { AppShell } from "@/components/app-shell";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import { formatNumber, formatRelativeTime, localePath, t, type Locale } from "@/i18n";
import { useAccount } from "@/lib/account";
import { API_BASE } from "@/lib/api-base";
import { listJobs, type JobPostingDTO } from "@/lib/jobs-api";
import { getOnboardingStatus, type OnboardingStatus } from "@/lib/onboarding";

type Landing = "loading" | "redirecting" | "error" | "today";

type BriefingState =
  | { kind: "loading" }
  | { kind: "ready"; items: JobPostingDTO[]; total: number; scored: number | null }
  | { kind: "error" };

const BRIEFING_SIZE = 5;
const SUMMARY_LIMIT = 180;

function isAbort(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

type JobStats = { total: number; scored: number };

/** Read the header counts; a failure degrades to the page total, never a guess. */
async function fetchStats(signal: AbortSignal): Promise<JobStats | null> {
  try {
    const response = await fetch(`${API_BASE}/jobs/stats?action=open&archived=false`, {
      cache: "no-store",
      signal,
    });
    if (!response.ok) {
      return null;
    }
    const body: unknown = await response.json();
    if (
      typeof body === "object" &&
      body !== null &&
      typeof (body as { total?: unknown }).total === "number" &&
      typeof (body as { scored?: unknown }).scored === "number"
    ) {
      return {
        total: (body as JobStats).total,
        scored: (body as JobStats).scored,
      };
    }
    return null;
  } catch (error) {
    if (isAbort(error)) {
      throw error;
    }
    return null;
  }
}

function parseDate(value: string | null): Date | null {
  if (!value) {
    return null;
  }
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

function postedAge(locale: Locale, postedAt: string | null): string {
  const date = parseDate(postedAt);
  if (!date) {
    return t(locale, "home.postedUnknown");
  }
  const days = Math.floor((Date.now() - date.getTime()) / 86_400_000);
  if (days <= 0) {
    return t(locale, "home.postedToday");
  }
  return formatRelativeTime(locale, -days, "day");
}

function summaryOf(description: string): string | null {
  const clean = description.replace(/\s+/g, " ").trim();
  if (!clean) {
    return null;
  }
  return clean.length > SUMMARY_LIMIT ? `${clean.slice(0, SUMMARY_LIMIT).trimEnd()}…` : clean;
}

function JobCard({ job, locale }: { job: JobPostingDTO; locale: Locale }) {
  const summary = summaryOf(job.description);
  return (
    <Card size="sm" data-testid="briefing-job">
      <CardHeader>
        <CardTitle>
          <a
            className="rounded-sm underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
            href={job.url}
            target="_blank"
            rel="noopener noreferrer"
          >
            {job.title}
          </a>
        </CardTitle>
        <CardDescription>
          {job.company} · {job.location ?? t(locale, "home.locationUnknown")}
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-wrap items-center gap-2">
        <Badge variant="outline">{job.source}</Badge>
        {job.score === null ? (
          <Badge variant="secondary">{t(locale, "home.unscored")}</Badge>
        ) : (
          <Badge>
            {t(locale, "home.scoreValue", {
              score: formatNumber(locale, Math.round(job.score)),
            })}
          </Badge>
        )}
        <span className="text-xs text-muted-foreground">{postedAge(locale, job.posted_at)}</span>
      </CardContent>
      {summary ? (
        <CardContent>
          <p className="text-sm text-muted-foreground">
            <span className="sr-only">{t(locale, "home.summaryLabel")}: </span>
            {summary}
          </p>
        </CardContent>
      ) : null}
    </Card>
  );
}

function Counts({
  total,
  scored,
  locale,
}: {
  total: number | null;
  scored: number | null;
  locale: Locale;
}) {
  return (
    <dl className="grid grid-cols-2 gap-3" data-testid="briefing-counts">
      <Card size="sm" className="min-w-28">
        <CardContent>
          <dt className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
            {t(locale, "home.summaryOpen")}
          </dt>
          <dd className="text-2xl font-semibold tabular-nums">
            {total === null ? t(locale, "home.summaryUnknown") : formatNumber(locale, total)}
          </dd>
        </CardContent>
      </Card>
      <Card size="sm" className="min-w-28">
        <CardContent>
          <dt className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
            {t(locale, "home.summaryScored")}
          </dt>
          <dd className="text-2xl font-semibold tabular-nums">
            {scored === null ? t(locale, "home.summaryUnknown") : formatNumber(locale, scored)}
          </dd>
        </CardContent>
      </Card>
    </dl>
  );
}

export default function Home({ locale }: { locale: Locale }) {
  const router = useRouter();
  const account = useAccount();
  const [landing, setLanding] = useState<Landing>("loading");
  const [status, setStatus] = useState<OnboardingStatus | null>(null);
  const [retryToken, setRetryToken] = useState(0);
  const [briefing, setBriefing] = useState<BriefingState>({ kind: "loading" });
  const [briefingRetry, setBriefingRetry] = useState(0);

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
        if (cancelled || isAbort(error)) {
          return;
        }
        setLanding("error");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [locale, retryToken, router]);

  const sample = status?.sample_data === true;

  useEffect(() => {
    if (landing !== "today" || sample) {
      return;
    }
    let cancelled = false;
    const controller = new AbortController();
    Promise.all([
      listJobs(
        {
          sort: "adjusted",
          direction: "desc",
          action: "open",
          archived: false,
          page: 1,
          page_size: BRIEFING_SIZE,
        },
        { signal: controller.signal },
      ),
      fetchStats(controller.signal),
    ])
      .then(([page, stats]) => {
        if (cancelled) {
          return;
        }
        setBriefing({
          kind: "ready",
          items: page.items,
          total: stats ? stats.total : page.total,
          scored: stats ? stats.scored : null,
        });
      })
      .catch((error: unknown) => {
        if (cancelled || isAbort(error)) {
          return;
        }
        setBriefing({ kind: "error" });
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [landing, sample, briefingRetry]);

  const retryLanding = useCallback(() => {
    setLanding("loading");
    setRetryToken((value) => value + 1);
  }, []);

  const settingsSourcesHref = localePath(locale, "/settings?tab=sources");
  const jobsHref = localePath(locale, "/jobs");
  const triageHref = localePath(locale, "/triage");
  const hasJobs = briefing.kind === "ready" && briefing.items.length > 0;

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, "/")}
    >
      <div className="mx-auto grid w-full max-w-4xl gap-6">
        <header className="grid gap-2">
          <h1 className="text-2xl font-semibold tracking-tight" id="today-heading">
            {t(locale, "home.title")}
          </h1>
          <p className="max-w-prose text-sm text-muted-foreground">{t(locale, "home.todayLede")}</p>
        </header>

        {landing === "loading" || landing === "redirecting" ? (
          <Card role="status" aria-busy="true" aria-live="polite">
            <CardContent className="flex items-center gap-3">
              <Skeleton className="size-4 rounded-full" />
              <span>
                {landing === "redirecting"
                  ? t(locale, "home.redirecting")
                  : t(locale, "home.loading")}
              </span>
            </CardContent>
          </Card>
        ) : null}

        {landing === "error" ? (
          <Card className="border-destructive/40" data-testid="landing-error" role="alert">
            <CardHeader>
              <CardTitle>{t(locale, "home.landingErrorHeading")}</CardTitle>
              <CardDescription>{t(locale, "home.landingErrorBody")}</CardDescription>
            </CardHeader>
            <CardFooter>
              <Button onClick={retryLanding}>
                <RefreshCw aria-hidden />
                {t(locale, "home.retry")}
              </Button>
            </CardFooter>
          </Card>
        ) : null}

        {landing === "today" ? (
          <div className="grid gap-6" data-testid="today-queue">
            <section aria-labelledby="briefing-heading" className="grid gap-4">
              <div className="flex flex-wrap items-end justify-between gap-3">
                <div>
                  <h2 id="briefing-heading" className="text-lg font-semibold">
                    {t(locale, "home.briefingHeading")}
                  </h2>
                  <p className="text-sm text-muted-foreground">{t(locale, "home.briefingLede")}</p>
                </div>
                <Counts
                  locale={locale}
                  total={briefing.kind === "ready" ? briefing.total : null}
                  scored={briefing.kind === "ready" ? briefing.scored : null}
                />
              </div>
              <Separator />

              {sample ? (
                <Card data-testid="sample-job">
                  <CardHeader>
                    <Badge variant="outline" className="w-fit">
                      {t(locale, "home.sampleBadge")}
                    </Badge>
                    <CardTitle>{t(locale, "home.sampleItemTitle")}</CardTitle>
                    <CardDescription>{t(locale, "home.sampleItemBody")}</CardDescription>
                  </CardHeader>
                  <CardFooter>
                    <p className="text-sm text-muted-foreground">{t(locale, "home.sampleQueueNote")}</p>
                  </CardFooter>
                </Card>
              ) : null}

              {!sample && briefing.kind === "loading" ? (
                <div className="grid gap-3" role="status" aria-busy="true" aria-live="polite">
                  <span className="sr-only">{t(locale, "home.briefingLoading")}</span>
                  {[0, 1, 2].map((row) => (
                    <Card key={row} size="sm">
                      <CardHeader>
                        <Skeleton className="h-5 w-3/5" />
                        <Skeleton className="h-4 w-2/5" />
                      </CardHeader>
                      <CardContent className="flex gap-2">
                        <Skeleton className="h-5 w-20 rounded-4xl" />
                        <Skeleton className="h-5 w-16 rounded-4xl" />
                      </CardContent>
                    </Card>
                  ))}
                </div>
              ) : null}

              {!sample && briefing.kind === "error" ? (
                <Card role="alert" data-testid="briefing-error">
                  <CardHeader>
                    <CardTitle className="flex items-center gap-2">
                      <CircleAlert className="size-4" aria-hidden />
                      {t(locale, "home.briefingErrorHeading")}
                    </CardTitle>
                    <CardDescription>{t(locale, "home.briefingErrorBody")}</CardDescription>
                  </CardHeader>
                  <CardFooter>
                    <Button
                      variant="outline"
                      onClick={() => {
                        setBriefing({ kind: "loading" });
                        setBriefingRetry((value) => value + 1);
                      }}
                    >
                      <RefreshCw aria-hidden />
                      {t(locale, "home.retry")}
                    </Button>
                  </CardFooter>
                </Card>
              ) : null}

              {!sample && briefing.kind === "ready" && briefing.items.length === 0 ? (
                <Card data-testid="today-empty">
                  <CardHeader>
                    <CardTitle className="flex items-center gap-2">
                      <BriefcaseBusiness className="size-4" aria-hidden />
                      {t(locale, "home.emptyQueueTitle")}
                    </CardTitle>
                    <CardDescription>{t(locale, "home.emptyQueueBody")}</CardDescription>
                  </CardHeader>
                  <CardFooter className="gap-2">
                    <Button asChild>
                      <Link href={settingsSourcesHref}>{t(locale, "home.emptyQueueCta")}</Link>
                    </Button>
                    <Button asChild variant="outline">
                      <Link href={jobsHref}>{t(locale, "home.openJobs")}</Link>
                    </Button>
                  </CardFooter>
                </Card>
              ) : null}

              {!sample && briefing.kind === "ready" && briefing.items.length > 0 ? (
                <ul className="grid list-none gap-3 p-0" aria-label={t(locale, "home.briefingListLabel")}>
                  {briefing.items.map((job) => (
                    <li key={job.id}>
                      <JobCard job={job} locale={locale} />
                    </li>
                  ))}
                </ul>
              ) : null}
            </section>

            <Card
              aria-labelledby="next-action-heading"
              className="border-primary/30 ring-primary/20"
              data-testid="next-action"
            >
              <CardHeader>
                <CardTitle
                  role="heading"
                  aria-level={2}
                  id="next-action-heading"
                  className="text-sm font-medium text-muted-foreground"
                >
                  {t(locale, "home.nextActionHeading")}
                </CardTitle>
                <CardDescription className="text-base text-foreground">
                  {sample
                    ? t(locale, "home.sampleNextAction")
                    : hasJobs
                      ? t(locale, "home.reviewNextAction")
                      : briefing.kind === "error"
                        ? t(locale, "home.errorNextAction")
                        : t(locale, "home.emptyNextAction")}
                </CardDescription>
              </CardHeader>
              <CardContent className="flex flex-wrap gap-2">
                {sample ? (
                  <Button asChild>
                    <Link href={localePath(locale, "/onboarding")}>
                      {t(locale, "home.sampleNextCta")}
                      <ArrowRight aria-hidden />
                    </Link>
                  </Button>
                ) : hasJobs ? (
                  <>
                    <Button asChild>
                      <Link href={triageHref}>
                        {t(locale, "home.reviewNextCta")}
                        <ArrowRight aria-hidden />
                      </Link>
                    </Button>
                    <Button asChild variant="outline">
                      <Link href={jobsHref}>{t(locale, "home.openJobs")}</Link>
                    </Button>
                  </>
                ) : (
                  <>
                    <Button asChild>
                      <Link href={settingsSourcesHref}>{t(locale, "home.emptyQueueCta")}</Link>
                    </Button>
                    <Button asChild variant="outline">
                      <Link href={jobsHref}>{t(locale, "home.openJobs")}</Link>
                    </Button>
                  </>
                )}
              </CardContent>
            </Card>
          </div>
        ) : null}
      </div>
    </AppShell>
  );
}
