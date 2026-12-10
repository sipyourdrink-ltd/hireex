"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowLeft, ArrowRight, CircleAlert, Inbox, RefreshCw } from "lucide-react";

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
import { EmptyState } from "@/components/ui/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import { TierRing } from "@/components/ui/tier-ring";
import { StatsStrip, type Stat } from "@/components/stats-strip";
import { formatNumber, localePath, t, type Locale } from "@/i18n";
import { experienceCopy, guidedStepLabel, GUIDED_STEPS } from "@/lib/experience";
import { useAccount } from "@/lib/account";
import { useExperience } from "@/lib/use-experience";
import { API_BASE } from "@/lib/api-base";
import { readProfileReadiness, type ProfileReadiness } from "@/lib/profile-readiness";
import { createDemoSession, getDemoStatus } from "@/lib/demo-client";
import { demoCopyFor } from "@/lib/demo-copy";
import {
  getJobDetail,
  listJobs,
  MAX_SCORE_BATCH,
  scoreJobs,
  JobsRequestError,
  type BulkScoreFailure,
  type JobPostingDTO,
} from "@/lib/jobs-api";
import { getOnboardingStatus, type OnboardingStatus } from "@/lib/onboarding";

type Landing = "loading" | "redirecting" | "error" | "today";

type BriefingState =
  | { kind: "loading" }
  | {
      kind: "ready";
      items: JobPostingDTO[];
      total: number;
      scored: number | null;
      applied: number | null;
      inProgress: number | null;
    }
  | { kind: "error" };

type ScoringState =
  | { phase: "idle" }
  | { phase: "busy"; attempted: number }
  | {
      phase: "complete";
      attempted: number;
      matched: number;
      failures: BulkScoreFailure[];
      refreshError?: unknown;
    }
  | { phase: "error"; attempted: number; matched: number; failures: BulkScoreFailure[]; error: unknown };

const MATCH_SIZE = 3;
const SCORE_BATCH = MAX_SCORE_BATCH;
const SCORE_PAGE_SIZE = 100;
const MAX_SCORE_PAGES = 5;

function isAbort(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

type JobStats = {
  total: number;
  scored: number;
  applied: number | null;
  in_progress: number | null;
};

function optionalCount(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

type BriefingSnapshot = Extract<BriefingState, { kind: "ready" }>;
type BriefingListener = (briefing: BriefingState) => void;

function readBriefing(
  signal: AbortSignal,
  preserveScores?: Map<string, number>,
): Promise<BriefingSnapshot> {
  return Promise.all([
    listJobs(
      {
        sort: "adjusted",
        direction: "desc",
        action: "open",
        archived: false,
        page: 1,
        page_size: SCORE_BATCH,
      },
      { signal },
    ),
    fetchStats(signal),
  ]).then(([page, stats]) => {
    const items = preserveScores
      ? page.items.map((item) => {
          if (item.score !== null) {
            return item;
          }
          const preserved = preserveScores.get(item.id);
          return preserved === undefined ? item : { ...item, score: preserved };
        })
      : page.items;
    return {
      kind: "ready" as const,
      items,
      total: stats ? stats.total : page.total,
      scored: stats ? stats.scored : null,
      applied: stats ? stats.applied : null,
      inProgress: stats ? stats.in_progress : null,
    };
  });
}

function mergeBriefingScores(
  current: BriefingState,
  incoming: BriefingSnapshot,
): BriefingSnapshot {
  if (current.kind !== "ready") {
    return incoming;
  }
  const currentScores = new Map<string, number>();
  for (const item of current.items) {
    if (item.score !== null) {
      currentScores.set(item.id, item.score);
    }
  }
  const items = incoming.items.map((item) => {
    const serverScore = item.score ?? currentScores.get(item.id) ?? null;
    return serverScore === item.score ? item : { ...item, score: serverScore };
  });
  return { ...incoming, items };
}

function subscribeBriefing(
  signal: AbortSignal,
  listener: BriefingListener,
  preserveScores?: Map<string, number>,
): { cancel: () => void } {
  let cancelled = false;
  readBriefing(signal, preserveScores).then(
    (incoming) => {
      if (cancelled || signal.aborted) {
        return;
      }
      listener(incoming);
    },
    (error: unknown) => {
      if (cancelled || signal.aborted || isAbort(error)) {
        return;
      }
      listener({ kind: "error" });
    },
  );
  return {
    cancel: () => {
      cancelled = true;
    },
  };
}

/** Read the pipeline counts; a failure degrades to the page total, never a guess. */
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
        applied: optionalCount((body as { applied?: unknown }).applied),
        in_progress: optionalCount((body as { in_progress?: unknown }).in_progress),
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

type ProgressStripProps = {
  total: number;
  scored: number | null;
  applied: number | null;
  inProgress: number | null;
  locale: Locale;
};

function ProgressStrip({
  total,
  scored,
  applied,
  inProgress,
  locale,
}: ProgressStripProps) {
  const count = (value: number | null) =>
    value === null ? t(locale, "home.summaryUnknown") : formatNumber(locale, value);
  const stats: Stat[] = [
    {
      id: "collected",
      label: t(locale, "home.progress.collected"),
      value: count(total),
    },
    {
      id: "matched",
      label: t(locale, "home.progress.matched"),
      value: count(scored),
      tone: "applied",
    },
    {
      id: "applied",
      label: t(locale, "home.progress.applied"),
      value: count(applied),
      tone: "next",
    },
    {
      id: "in_progress",
      label: t(locale, "home.progress.inProgress"),
      value: count(inProgress),
    },
  ];
  return (
    <section aria-label={t(locale, "home.progress.label")} data-testid="progress-strip">
      <StatsStrip stats={stats} />
    </section>
  );
}

function MatchCard({
  job,
  reason,
  locale,
}: {
  job: JobPostingDTO;
  reason: string | undefined;
  locale: Locale;
}) {
  const score = job.score === null ? null : Math.round(job.score);
  const jobsHref = `${localePath(locale, "/jobs")}?job=${encodeURIComponent(job.id)}`;
  return (
    <Card size="sm" className="match-card h-full min-w-0" data-testid="match-card">
      <CardHeader>
        <div className="flex items-start gap-3">
          {score === null ? (
            <Badge variant="secondary" className="h-8 shrink-0 rounded-lg px-2.5 text-sm">
              {t(locale, "home.matches.new")}
            </Badge>
          ) : (
            <TierRing locale={locale} score={score} size={56} />
          )}
          <div className="min-w-0">
            <CardTitle className="break-words">
              <Link
                className="rounded-sm underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
                href={jobsHref}
              >
                {job.title}
              </Link>
            </CardTitle>
            <CardDescription className="break-words">
              {job.company} · {job.location ?? t(locale, "home.locationUnknown")}
            </CardDescription>
          </div>
        </div>
      </CardHeader>
      {reason ? (
        <CardContent>
          <p className="break-words text-sm text-muted-foreground" data-testid="match-reason">
            {reason}
          </p>
        </CardContent>
      ) : null}
      <CardFooter className="mt-auto">
        <Button asChild variant="outline" size="sm" className="min-h-11 sm:min-h-8">
          <Link href={jobsHref}>
            {t(locale, "home.matches.review")}
            {locale === "he" ? <ArrowLeft aria-hidden /> : <ArrowRight aria-hidden />}
          </Link>
        </Button>
      </CardFooter>
    </Card>
  );
}

type DiscoveryResult =
  | { kind: "batch"; ids: string[] }
  | { kind: "exhausted"; scanned: number };

async function discoverUnscoredBatch(
  signal: AbortSignal,
): Promise<DiscoveryResult> {
  const candidates: string[] = [];
  let scanned = 0;
  for (let page = 1; page <= MAX_SCORE_PAGES && candidates.length < SCORE_BATCH; page += 1) {
    const result = await listJobs(
      {
        sort: "recent",
        action: "open",
        archived: false,
        page,
        page_size: SCORE_PAGE_SIZE,
      },
      { signal },
    );
    scanned += result.items.length;
    for (const job of result.items) {
      if (job.action === "open" && !job.archived && job.score === null && !candidates.includes(job.id)) {
        candidates.push(job.id);
        if (candidates.length >= SCORE_BATCH) {
          break;
        }
      }
    }
    if (!result.has_next) {
      break;
    }
  }
  if (candidates.length > 0) {
    return { kind: "batch", ids: candidates.slice(0, SCORE_BATCH) };
  }
  return { kind: "exhausted", scanned };
}

function failureDetail(error: unknown): string | null {
  return error instanceof JobsRequestError && typeof error.detail === "string" && error.detail.length > 0
    ? error.detail
    : null;
}

function HomeDemoEntry({ locale, account }: { locale: Locale; account: { user: unknown; status: string } }) {
  const [available, setAvailable] = useState(false);
  const [entering, setEntering] = useState(false);
  const [failed, setFailed] = useState(false);
  const router = useRouter();

  useEffect(() => {
    if (account.user !== null || account.status !== "unavailable") {
      return;
    }
    const controller = new AbortController();
    getDemoStatus(controller.signal)
      .then((isAvailable) => setAvailable(isAvailable))
      .catch(() => setAvailable(false));
    return () => controller.abort();
  }, [account.user, account.status]);

  if (account.user !== null || account.status !== "unavailable" || !available) {
    return null;
  }

  return (
    <section data-testid="home-demo-entry" className="grid gap-2">
      <h2 className="text-base font-semibold">{demoCopyFor(locale, "demo.entry.title")}</h2>
      <p className="max-w-prose text-sm text-muted-foreground">{demoCopyFor(locale, "demo.entry.lede")}</p>
      {failed ? (
        <p role="alert" className="text-sm text-destructive">
          {demoCopyFor(locale, "demo.entry.error")}
        </p>
      ) : null}
      <div>
        <Button
          type="button"
          variant="outline"
          disabled={entering}
          onClick={() => {
            if (entering) return;
            setFailed(false);
            setEntering(true);
            createDemoSession()
              .then(() => {
                router.refresh();
                router.push(localePath(locale, "/"));
              })
              .catch(() => {
                setFailed(true);
                setEntering(false);
              });
          }}
        >
          {entering
            ? demoCopyFor(locale, "demo.entry.entering")
            : failed
              ? demoCopyFor(locale, "demo.entry.retry")
              : demoCopyFor(locale, "demo.entry.cta")}
        </Button>
      </div>
    </section>
  );
}

export default function Home({ locale }: { locale: Locale }) {
  const router = useRouter();
  const account = useAccount();
  const experience = useExperience();
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [landing, setLanding] = useState<Landing>("loading");
  const [status, setStatus] = useState<OnboardingStatus | null>(null);
  const [retryToken, setRetryToken] = useState(0);
  const [briefing, setBriefing] = useState<BriefingState>({ kind: "loading" });
  const [briefingRetry, setBriefingRetry] = useState(0);
  const [profileGate, setProfileGate] = useState<ProfileReadiness>("loading");
  const [profileRetry, setProfileRetry] = useState(0);
  const profileRecoveryPending = useRef(false);
  const profileRecoveryFailedIds = useRef(false);
  const profileRecoveryTarget = useRef<HTMLDivElement>(null);
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [scoring, setScoring] = useState<ScoringState>({ phase: "idle" });
  const scoringInFlight = useRef(false);
  const scoringSequence = useRef(0);
  const scoringController = useRef<AbortController | null>(null);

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
  const profileReady = profileGate === "ready";

  useEffect(() => {
    if (landing !== "today" || sample) return;
    const controller = new AbortController();
    void readProfileReadiness(controller.signal).then((next) => {
      if (!controller.signal.aborted) setProfileGate(next);
    });
    return () => controller.abort();
  }, [landing, sample, profileRetry]);

  // User-initiated recovery owns focus until it settles or the user moves away.
  // Initial/background profile reads never move focus.
  useEffect(() => {
    if (!profileRecoveryPending.current || profileGate === "loading") return;
    const region = profileRecoveryTarget.current;
    if (!region) return;
    const active = document.activeElement;
    if (active !== document.body && !region.contains(active)) {
      profileRecoveryPending.current = false;
      return;
    }
    const target = (profileRecoveryFailedIds.current && profileGate === "ready"
      ? region.querySelector<HTMLElement>("[data-retry-failed]:not(:disabled)") : null)
      ?? region.querySelector<HTMLElement>("a[href], button:not(:disabled)");
    if (target) {
      profileRecoveryPending.current = false;
      target.focus();
    } else {
      // Briefing can still be loading after a successful profile retry.
      region.focus();
    }
  }, [profileGate, briefing]);

  // The header and Today each validate their own response. Only the caller owns focus.
  useEffect(() => {
    const retry = (event: Event) => {
      // A preflight already resolved this surface. Refresh only its peer.
      if (event instanceof CustomEvent && event.detail === "today") return;
      setProfileGate("loading");
      setProfileRetry((value) => value + 1);
    };
    window.addEventListener("hireex:retry-profile", retry);
    return () => window.removeEventListener("hireex:retry-profile", retry);
  }, []);

  const retryProfile = useCallback(() => {
    profileRecoveryPending.current = true;
    profileRecoveryTarget.current?.focus();
    window.dispatchEvent(new Event("hireex:retry-profile"));
  }, []);

  const loadBriefing = useCallback(
    async (
      signal: AbortSignal,
      preserveScores?: Map<string, number>,
    ) => {
      const incoming = await readBriefing(signal, preserveScores);
      setBriefing((current) => mergeBriefingScores(current, incoming));
    },
    [],
  );

  useEffect(() => {
    if (landing !== "today" || sample) {
      return;
    }
    const controller = new AbortController();
    const subscription = subscribeBriefing(
      controller.signal,
      (next) => {
        setBriefing((current) =>
          next.kind === "ready" ? mergeBriefingScores(current, next) : next,
        );
      },
    );
    return () => {
      subscription.cancel();
      controller.abort();
    };
  }, [landing, sample, briefingRetry]);

  const matchItems = useMemo(
    () => (briefing.kind === "ready" ? briefing.items.slice(0, MATCH_SIZE) : []),
    [briefing],
  );

  useEffect(() => {
    if (!profileReady || matchItems.length === 0) {
      return;
    }
    let cancelled = false;
    const controller = new AbortController();
    const scored = matchItems.filter((job) => job.score !== null);
    Promise.allSettled(
      scored.map((job) => getJobDetail(job.id, {}, { signal: controller.signal })),
    )
      .then((results) => {
        if (cancelled) {
          return;
        }
        const next: Record<string, string> = {};
        results.forEach((result, index) => {
          if (result.status !== "fulfilled") {
            return;
          }
          const criterion = result.value.evaluation?.criteria[0]?.name;
          if (criterion) {
            next[scored[index].id] = criterion;
          }
        });
        setReasons(next);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [matchItems, profileReady]);

  const retryLanding = useCallback(() => {
    setLanding("loading");
    setRetryToken((value) => value + 1);
  }, []);

  const retryBriefing = useCallback(() => {
    setBriefing({ kind: "loading" });
    setScoring((current) =>
      current.phase === "complete" && current.refreshError
        ? { ...current, refreshError: undefined }
        : current,
    );
    setBriefingRetry((value) => value + 1);
  }, []);

  useEffect(
    () => () => {
      scoringController.current?.abort();
    },
    [],
  );

  const runMatching = useCallback(
    async (retryIds?: readonly string[]) => {
      if (!profileReady || scoringInFlight.current) {
        return;
      }
      const previousScoring = scoring;
      scoringInFlight.current = true;
      const sequence = ++scoringSequence.current;
      const controller = new AbortController();
      scoringController.current = controller;
      const isCurrent = () => {
        if (scoringSequence.current !== sequence || controller.signal.aborted) {
          return false;
        }
        return true;
      };
      let attempted = 0;
      try {
        const discovery = retryIds
          ? { kind: "batch" as const, ids: [...new Set(retryIds)] }
          : await discoverUnscoredBatch(controller.signal);
        if (discovery.kind === "exhausted") {
          if (isCurrent()) {
            setScoring({
              phase: "error",
              attempted: 0,
              matched: 0,
              failures: [],
              error: new JobsRequestError(
                502,
                "discovery_exhausted",
                `scanned ${discovery.scanned} postings`,
              ),
            });
          }
          return;
        }
        const ids = discovery.ids;
        if (ids.length === 0) {
          if (isCurrent()) {
            setScoring({ phase: "idle" });
          }
          return;
        }
        attempted = ids.length;
        setScoring({ phase: "busy", attempted });

        // Recheck just before dispatch: the profile may have been cleared
        // in another tab since Today first loaded or while listing jobs.
        const latestProfile = await readProfileReadiness(controller.signal);
        if (!isCurrent()) return;
        if (latestProfile !== "ready") {
          profileRecoveryPending.current = true;
          profileRecoveryFailedIds.current = Boolean(retryIds?.length);
          setProfileGate(latestProfile);
          window.dispatchEvent(new CustomEvent("hireex:retry-profile", { detail: "today" }));
          setScoring(previousScoring);
          return;
        }

        const result = await scoreJobs(ids, { signal: controller.signal });
        if (!isCurrent()) {
          return;
        }

        const matched = result.results.length;
        let refreshError: unknown = null;
        let confirmedScores: Map<string, number> | undefined;

        if (result.results.length > 0) {
          confirmedScores = new Map<string, number>(
            result.results.map((item) => [item.posting_id, item.score]),
          );
          setBriefing((current) =>
            current.kind === "ready"
              ? {
                  ...current,
                  items: current.items.map((item) => {
                    const confirmed = confirmedScores?.get(item.id);
                    return confirmed === undefined ? item : { ...item, score: confirmed };
                  }),
                }
              : current,
          );
        }

        setScoring({
          phase: "complete",
          attempted: ids.length,
          matched,
          failures: result.errors,
        });

        try {
          await loadBriefing(controller.signal, confirmedScores);
        } catch (error) {
          if (!isCurrent() || isAbort(error)) {
            return;
          }
          refreshError = error;
          setScoring({
            phase: "complete",
            attempted: ids.length,
            matched,
            failures: result.errors,
            refreshError,
          });
        }
      } catch (error) {
        if (!isCurrent() || isAbort(error)) {
          return;
        }
        setScoring({
          phase: "error",
          attempted,
          matched: 0,
          failures: [],
          error,
        });
      } finally {
        if (scoringSequence.current === sequence) {
          scoringInFlight.current = false;
          if (scoringController.current === controller) {
            scoringController.current = null;
          }
        }
      }
    },
    [loadBriefing, profileReady, scoring],
  );

  const onboardingHref = localePath(locale, "/onboarding");
  const ingestHref = localePath(locale, "/ingest");
  const triageHref = localePath(locale, "/triage");

  const ready = briefing.kind === "ready" ? briefing : null;
  const statsTotal = ready ? ready.total : 0;
  const statsScored = ready ? ready.scored : null;
  const applied = ready ? ready.applied : null;
  const inProgress = ready ? ready.inProgress : null;
  const unscoredRemaining =
    ready && statsScored !== null ? Math.max(0, ready.total - statsScored) : null;
  const visibleUnscored = ready
    ? ready.items.filter((job) => job.score === null && job.action === "open" && !job.archived)
    : [];
  const jobTitles = new Map((ready?.items ?? []).map((job) => [job.id, job.title]));
  const failedIds = scoring.phase === "complete" ? scoring.failures.map((failure) => failure.posting_id) : [];
  const showMatch = Boolean(
    profileReady && ready && !sample && ready.total > 0 && (unscoredRemaining === null || unscoredRemaining > 0 || visibleUnscored.length > 0),
  );
  const showReview = Boolean(profileReady && ready && !sample && ready.total > 0 && !showMatch);
  const ForwardArrow = locale === "he" ? ArrowLeft : ArrowRight;

  const guidedMode = experience.mode === "guided" && !experience.isError;
  const guidedSteps = (
    <ol data-testid="guided-steps" className="flex flex-wrap gap-2" aria-label={experienceCopy(locale, "experience.guided.title")}>
      {GUIDED_STEPS.map((step) => (
        <li key={step} aria-current={step === "collect" && ready?.total === 0 ? "step" : undefined} className="rounded-full border px-3 py-1 text-sm">
          {guidedStepLabel(step, locale)}
        </li>
      ))}
    </ol>
  );
  const advancedTools = (
    <section data-testid="all-tools" aria-label={experienceCopy(locale, "experience.allTools")}>
      <Button type="button" variant="outline" aria-expanded={advancedOpen} aria-controls="home-all-tools-panel" onClick={() => setAdvancedOpen((open) => !open)}>
        {experienceCopy(locale, "experience.allTools")}
      </Button>
      {advancedOpen ? (
        <div id="home-all-tools-panel" className="grid gap-3 pt-3">
          <ul className="grid gap-2">
            {[
              { href: localePath(locale, "/jobs"), label: t(locale, "nav.jobs") },
              { href: localePath(locale, "/discovery"), label: t(locale, "nav.discovery") },
              { href: localePath(locale, "/agent"), label: t(locale, "nav.agent") },
              { href: localePath(locale, "/stats"), label: t(locale, "nav.insights") },
              { href: localePath(locale, "/settings"), label: t(locale, "nav.settings") },
              { href: localePath(locale, "/data"), label: t(locale, "nav.data") },
              { href: localePath(locale, "/account"), label: t(locale, "nav.account") },
            ].map((item) => (
              <li key={item.href}>
                <Link href={item.href}>{item.label}</Link>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, "/")}
    >
      <div className="mx-auto grid w-full max-w-4xl gap-8" data-experience-mode={experience.mode}>
        <header className="grid gap-2">
          <h1 className="text-2xl font-semibold tracking-tight" id="today-heading">
            {t(locale, "home.title")}
          </h1>
          <p className="max-w-prose text-sm text-muted-foreground">{t(locale, "home.today.lede")}</p>
          <HomeDemoEntry locale={locale} account={account} />
          {guidedMode ? (
            <div className="grid gap-2">
              <h2 className="text-base font-semibold">{experienceCopy(locale, "experience.guided.title")}</h2>
              <p className="text-sm text-muted-foreground">{experienceCopy(locale, "experience.guided.lede")}</p>
              {guidedSteps}
            </div>
          ) : null}
          {experience.mode === "power" && !experience.isError ? (
            <div data-testid="power-tools" className="grid gap-2">
              <h2 className="text-base font-semibold">{experienceCopy(locale, "experience.power.title")}</h2>
              <p className="text-sm text-muted-foreground">{experienceCopy(locale, "experience.power.lede")}</p>
              <ul className="grid gap-2">
                {[
                  { href: localePath(locale, "/stats"), label: t(locale, "nav.insights") },
                  { href: localePath(locale, "/operator"), label: t(locale, "nav.operator") },
                  { href: localePath(locale, "/data"), label: t(locale, "nav.data") },
                  { href: localePath(locale, "/agent"), label: t(locale, "nav.agent") },
                ].map((item) => (
                  <li key={item.href}>
                    <Link href={item.href}>{item.label}</Link>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {experience.isError ? (
            <p role="alert" className="text-sm text-destructive">
              {experienceCopy(locale, "experience.sync.error")}
            </p>
          ) : null}
          {guidedMode ? advancedTools : null}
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
          <div className="grid gap-8" data-testid="today-queue">
            <Card
              aria-labelledby="next-step-heading"
              data-testid="next-step"
              className="today-card border-primary/40 ring-primary/20"
            >
              <CardHeader>
                <CardTitle
                  role="heading"
                  aria-level={2}
                  id="next-step-heading"
                  className="text-sm font-medium text-muted-foreground"
                >
                  {t(locale, "home.nextStep.heading")}
                </CardTitle>

                {!sample && (profileGate === "loading" || (profileReady && briefing.kind === "loading")) ? (
                  <div className="grid gap-2" role="status" aria-busy="true" aria-live="polite">
                    <span className="sr-only">{t(locale, profileGate === "loading" ? "home.profile.loading" : "home.briefingLoading")}</span>
                    <Skeleton className="h-5 w-2/5" />
                    <Skeleton className="h-4 w-3/5" />
                  </div>
                ) : null}

                {profileReady && briefing.kind === "error" ? (
                  <>
                    <CardTitle className="flex items-center gap-2">
                      <CircleAlert className="size-4" aria-hidden />
                      {t(locale, "home.briefingErrorHeading")}
                    </CardTitle>
                    <CardDescription>{t(locale, "home.briefingErrorBody")}</CardDescription>
                  </>
                ) : null}

                {!sample && profileGate === "missing" ? (
                  <>
                    <CardTitle>{t(locale, "home.profile.missingTitle")}</CardTitle>
                    <CardDescription>{t(locale, "home.profile.missingBody")}</CardDescription>
                  </>
                ) : null}
                {!sample && profileGate === "unavailable" ? (
                  <div role="alert" className="grid gap-1">
                    <CardTitle>{t(locale, "home.profile.unavailableTitle")}</CardTitle>
                    <CardDescription>{t(locale, "home.profile.unavailableBody")}</CardDescription>
                  </div>
                ) : null}

                {sample ? (
                  <>
                    <CardTitle>{t(locale, "home.nextStep.upload.title")}</CardTitle>
                    <CardDescription>{t(locale, "home.nextStep.upload.body")}</CardDescription>
                  </>
                ) : null}

                {profileReady && ready && !sample && ready.total === 0 ? (
                  <>
                    <CardTitle>{t(locale, "home.nextStep.collect.title")}</CardTitle>
                    <CardDescription>{t(locale, "home.nextStep.collect.body")}</CardDescription>
                  </>
                ) : null}

                {showMatch && ready ? (
                  <>
                    <CardTitle>{t(locale, "home.nextStep.match.title")}</CardTitle>
                    <CardDescription>
                      {unscoredRemaining !== null
                        ? t(locale, "home.nextStep.match.remaining", {
                            remaining: formatNumber(locale, unscoredRemaining),
                          })
                        : t(locale, "home.nextStep.match.body", {
                            total: formatNumber(locale, ready.total),
                          })}
                    </CardDescription>
                  </>
                ) : null}

                {showReview && ready ? (
                  <>
                    <CardTitle>{t(locale, "home.nextStep.review.title")}</CardTitle>
                    <CardDescription>
                      {t(locale, "home.nextStep.review.body", {
                        scored: formatNumber(locale, statsScored ?? 0),
                        total: formatNumber(locale, ready.total),
                      })}
                    </CardDescription>
                  </>
                ) : null}
              </CardHeader>

              <CardContent ref={profileRecoveryTarget} tabIndex={-1} role="group" aria-labelledby="next-step-heading" className="flex flex-col gap-3">
                {profileReady && briefing.kind === "error" ? (
                  <div>
                    <Button onClick={retryBriefing} className="today-cta whitespace-normal h-auto min-h-11">
                      <RefreshCw aria-hidden />
                      {t(locale, "home.retry")}
                    </Button>
                  </div>
                ) : null}

                {!sample && profileGate === "missing" ? (
                  <div>
                    <Button asChild className="today-cta whitespace-normal h-auto min-h-11">
                      <Link href={onboardingHref}>
                        {t(locale, "home.profile.add")}
                        <ForwardArrow aria-hidden />
                      </Link>
                    </Button>
                  </div>
                ) : null}
                {!sample && profileGate === "unavailable" ? (
                  <div>
                    <Button onClick={retryProfile} className="today-cta whitespace-normal h-auto min-h-11">
                      <RefreshCw aria-hidden />
                      {t(locale, "home.profile.retry")}
                    </Button>
                  </div>
                ) : null}

                {sample ? (
                  <div>
                    <Button asChild className="today-cta whitespace-normal h-auto min-h-11">
                      <Link href={onboardingHref}>
                        {t(locale, "home.nextStep.upload.cta")}
                        <ForwardArrow aria-hidden />
                      </Link>
                    </Button>
                  </div>
                ) : null}

                {profileReady && ready && !sample && ready.total === 0 ? (
                  <div>
                    <Button asChild className="today-cta whitespace-normal h-auto min-h-11">
                      <Link href={ingestHref}>
                        {t(locale, "home.nextStep.collect.cta")}
                        <ForwardArrow aria-hidden />
                      </Link>
                    </Button>
                  </div>
                ) : null}

                {showMatch ? (
                  <div className="flex flex-col gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <Button
                        onClick={() => void runMatching()}
                        disabled={scoring.phase === "busy"}
                        className="today-cta whitespace-normal h-auto min-h-11"
                      >
                        {scoring.phase === "busy"
                          ? t(locale, "home.nextStep.match.busy")
                          : scoring.phase === "complete"
                            ? t(locale, "home.nextStep.match.retry")
                            : t(locale, "home.nextStep.match.cta")}
                        <ForwardArrow aria-hidden className={locale === "he" ? "rtl:-scale-x-100" : undefined} />
                      </Button>
                      {scoring.phase === "complete" && failedIds.length > 0 ? (
                        <Button variant="outline" data-retry-failed onClick={() => void runMatching(failedIds)}>
                          <RefreshCw aria-hidden />
                          {t(locale, "home.nextStep.match.retryFailed")}
                        </Button>
                      ) : null}
                      {(scoring.phase === "complete" && scoring.refreshError) || scoring.phase === "error" ? (
                        <Button variant="outline" onClick={retryBriefing}>
                          <RefreshCw aria-hidden />
                          {t(locale, "home.nextStep.match.refreshRetry")}
                        </Button>
                      ) : null}
                    </div>
                    <div aria-live="polite" role="status">
                      {scoring.phase === "busy" ? (
                        <p className="text-sm text-muted-foreground">
                          {t(locale, "home.nextStep.match.progress", {
                            count: formatNumber(locale, scoring.attempted),
                          })}
                        </p>
                      ) : null}
                      {scoring.phase === "complete" ? (
                        <div className="grid gap-2">
                          <p className="text-sm">
                            {t(locale, "home.nextStep.match.progressDone", {
                              matched: formatNumber(locale, scoring.matched),
                              attempted: formatNumber(locale, scoring.attempted),
                            })}
                          </p>
                          {scoring.refreshError ? (
                            <p className="text-sm text-destructive" role="alert">
                              {t(locale, "home.nextStep.match.refreshError")}
                            </p>
                          ) : null}
                          {scoring.failures.length > 0 ? (
                            <details className="text-sm">
                              <summary>{t(locale, "home.nextStep.match.failures", { count: formatNumber(locale, scoring.failures.length) })}</summary>
                              <ul className="grid gap-1 pt-2">
                                {scoring.failures.map((failure) => (
                                  <li key={failure.posting_id}>
                                    {jobTitles.get(failure.posting_id) ?? failure.posting_id} — {failure.detail}
                                  </li>
                                ))}
                              </ul>
                            </details>
                          ) : null}
                        </div>
                      ) : null}
                    </div>
                    {scoring.phase === "error" ? (
                      <p className="text-sm text-destructive" role="alert">
                        {(scoring.error as JobsRequestError)?.code === "discovery_exhausted"
                          ? t(locale, "home.nextStep.match.discoveryExhausted", {
                              scanned: formatNumber(locale, Number.isFinite(Number(String((scoring.error as JobsRequestError).detail).match(/\d+/)?.[0])) ? Number(String((scoring.error as JobsRequestError).detail).match(/\d+/)?.[0]) : 0),
                            })
                          : failureDetail(scoring.error)
                            ? t(locale, "home.nextStep.match.errorDetail", { detail: failureDetail(scoring.error) as string })
                            : t(locale, "home.nextStep.match.error")}
                      </p>
                    ) : null}
                  </div>
                ) : null}

                {showReview ? (
                  <div>
                    <Button asChild className="today-cta whitespace-normal h-auto min-h-11">
                      <Link href={triageHref}>
                        {t(locale, "home.nextStep.review.cta")}
                        <ForwardArrow aria-hidden />
                      </Link>
                    </Button>
                  </div>
                ) : null}
              </CardContent>
            </Card>

            {sample ? (
              <Card data-testid="sample-job" className="today-card today-card--sample">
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
            ) : (
              <ProgressStrip
                locale={locale}
                total={statsTotal}
                scored={statsScored}
                applied={applied ?? 0}
                inProgress={inProgress ?? 0}
              />
            )}

            {profileReady && !sample && ready && ready.items.length > 0 ? (
              <section aria-labelledby="matches-heading" className="grid gap-4">
                <div className="grid gap-1">
                  <h2 id="matches-heading" className="text-lg font-semibold">
                    {t(locale, "home.matches.heading")}
                  </h2>
                  <p className="text-sm text-muted-foreground">{t(locale, "home.matches.lede")}</p>
                </div>
                <ul className="grid list-none gap-3 p-0 sm:grid-cols-2 lg:grid-cols-3">
                  {matchItems.map((job) => (
                    <li key={job.id} className="min-w-0">
                      <MatchCard job={job} reason={reasons[job.id]} locale={locale} />
                    </li>
                  ))}
                </ul>
              </section>
            ) : null}

            {profileReady && !sample && ready && ready.items.length === 0 && ready.total > 0 ? (
              <section aria-labelledby="matches-heading" className="grid gap-4">
                <div className="grid gap-1">
                  <h2 id="matches-heading" className="text-lg font-semibold">
                    {t(locale, "home.matches.heading")}
                  </h2>
                  <p className="text-sm text-muted-foreground">{t(locale, "home.matches.lede")}</p>
                </div>
                <EmptyState
                  className="today-empty"
                  icon={Inbox}
                  title={t(locale, "home.matches.empty")}
                  action={
                    <Button asChild className="today-cta whitespace-normal h-auto min-h-11">
                      <Link href={triageHref}>
                        {t(locale, "home.matches.review")}
                        <ForwardArrow aria-hidden />
                      </Link>
                    </Button>
                  }
                />
              </section>
            ) : null}
          </div>
        ) : null}
      </div>
    </AppShell>
  );
}
