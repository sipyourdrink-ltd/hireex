"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import {
  Building2,
  ChevronRight,
  CircleAlert,
  Compass,
  Download,
  RefreshCw,
  ScanSearch,
  Eye,
} from "lucide-react";

import laneCopy from "@/messages/lanes/agent-workbench.json";

import AgentDataPage from "@/components/agent-data";
import { AppShell } from "@/components/app-shell";
import DiscoveryPage from "@/components/discovery";
import { IngestPage, ScorePage } from "@/components/stats";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { formatNumber, localePath, type Locale, type MessageValues } from "@/i18n";
import { runLabel } from "@/lib/agent-refinement";
import { useAccount } from "@/lib/account";
import { API_BASE } from "@/lib/api-base";
import { useExperience } from "@/lib/use-experience";

type LaneKey = keyof (typeof laneCopy)["en"];

function tc(locale: Locale, key: LaneKey, values: MessageValues = {}): string {
  const catalog = laneCopy[locale] as Partial<Record<LaneKey, string>>;
  const template = catalog[key] ?? laneCopy.en[key];
  return template.replace(/\{(\w+)\}/g, (_match, name: string) => String(values[name] ?? ""));
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

type OverviewData = {
  runStatus: string | null;
  runId: string | null;
  total: number;
  scored: number;
  unscored: number;
  open: number;
  companies: number;
};

const OPEN_STATUSES = ["queued", "active", "paused"];

async function fetchJson(path: string): Promise<unknown> {
  const response = await fetch(`${API_BASE}${path}`, { cache: "no-store" });
  if (!response.ok) {
    throw new Error(`request failed with ${response.status}`);
  }
  return response.json();
}

function parseOverview(runsBody: unknown, statsBody: unknown, companiesBody: unknown): OverviewData | null {
  if (!isRecord(runsBody) || !Array.isArray(runsBody.items)) {
    return null;
  }
  if (!isRecord(statsBody) || !isRecord(statsBody.jobs) || !isRecord(statsBody.scores)) {
    return null;
  }
  if (!isRecord(companiesBody) || !Array.isArray(companiesBody.items)) {
    return null;
  }
  const runs = runsBody.items.filter(
    (entry): entry is Record<string, unknown> => isRecord(entry) && typeof entry.status === "string",
  );
  const current =
    runs.find((entry) => OPEN_STATUSES.includes(String(entry.status))) ?? runs[0] ?? null;
  const total = asNumber(statsBody.jobs.total);
  const scored = asNumber(statsBody.scores.scored);
  const unscored = asNumber(statsBody.scores.unscored_collected);
  if (total === null || scored === null || unscored === null) {
    return null;
  }
  let open = 0;
  if (Array.isArray(statsBody.jobs.by_action)) {
    for (const entry of statsBody.jobs.by_action) {
      if (isRecord(entry) && entry.action === "open") {
        open = asNumber(entry.count) ?? 0;
      }
    }
  }
  return {
    runStatus: current ? String(current.status) : null,
    runId: current && typeof current.id === "string" ? String(current.id).slice(0, 8) : null,
    total,
    scored,
    unscored,
    open,
    companies: companiesBody.items.length,
  };
}

function stageState(
  locale: Locale,
  kind: "active" | "ready" | "empty" | "failed",
): { label: string; variant: "default" | "secondary" | "outline" | "destructive" } {
  if (kind === "active") {
    return { label: tc(locale, "agentWorkbench.stageActive"), variant: "default" };
  }
  if (kind === "ready") {
    return { label: tc(locale, "agentWorkbench.stageReady"), variant: "secondary" };
  }
  if (kind === "failed") {
    return { label: tc(locale, "agentWorkbench.stageFailed"), variant: "destructive" };
  }
  return { label: tc(locale, "agentWorkbench.stageEmpty"), variant: "outline" };
}

type Stage = {
  id: string;
  icon: typeof Compass;
  title: string;
  state: "active" | "ready" | "empty" | "failed";
  detail: string;
  tab: "discover" | "collect" | "match" | null;
  href?: string;
};

export default function AgentWorkbenchPage({ locale }: { locale: Locale }) {
  const account = useAccount();
  const experience = useExperience();
  const [tab, setTab] = useState("overview");
  const [data, setData] = useState<OverviewData | null>(null);
  const [error, setError] = useState(false);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    if (tab !== "overview") {
      return;
    }
    let cancelled = false;
    Promise.all([
      fetchJson("/discovery/runs?page=1&page_size=5"),
      fetchJson("/stats?window=30d"),
      fetchJson("/agent/companies"),
    ])
      .then(([runs, stats, companies]) => {
        if (cancelled) {
          return;
        }
        const parsed = parseOverview(runs, stats, companies);
        if (!parsed) {
          setError(true);
          return;
        }
        setData(parsed);
        setError(false);
      })
      .catch(() => {
        if (!cancelled) {
          setError(true);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [tab, version]);

  const stages: Stage[] = data
    ? [
        {
          id: "discover",
          icon: Compass,
          title: tc(locale, "agentWorkbench.stageDiscover"),
          state:
            data.runStatus === null
              ? "empty"
              : ["active", "queued", "paused"].includes(data.runStatus)
                ? "active"
                : data.runStatus === "failed" || data.runStatus === "limit_reached"
                  ? "failed"
                  : "ready",
          detail:
            data.runStatus === null
              ? tc(locale, "agentWorkbench.noRun")
              : tc(locale, "agentWorkbench.stageDiscoverCount", { status: runLabel(locale, data.runStatus) }),
          tab: "discover",
        },
        {
          id: "collect",
          icon: Download,
          title: tc(locale, "agentWorkbench.stageCollect"),
          state: data.total > 0 ? "ready" : "empty",
          detail: tc(locale, "agentWorkbench.stageCollectCount", {
            count: formatNumber(locale, data.total),
          }),
          tab: "collect",
        },
        {
          id: "match",
          icon: ScanSearch,
          title: tc(locale, "agentWorkbench.stageMatch"),
          state: data.scored > 0 ? "ready" : "empty",
          detail: tc(locale, "agentWorkbench.stageMatchCount", {
            count: formatNumber(locale, data.scored),
            unscored: formatNumber(locale, data.unscored),
          }),
          tab: "match",
        },
        {
          id: "review",
          icon: Eye,
          title: tc(locale, "agentWorkbench.stageReview"),
          state: data.open > 0 ? "ready" : "empty",
          detail: tc(locale, "agentWorkbench.stageReviewCount", {
            count: formatNumber(locale, data.open),
          }),
          tab: null,
          href: localePath(locale, "/jobs?view=review"),
        },
      ]
    : [];

  const guided =
    experience.mode === "guided" && !experience.isError && !experience.isLoading;

  const guidedSummary =
    guided && data
      ? stages.map((stage) => `${stage.title}: ${stage.detail}`).join(" · ")
      : null;

  const goToTab = (next: string) => {
    if (next === "overview" && tab !== "overview") {
      setData(null);
      setError(false);
    }
    setTab(next);
  };

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, "/agent")}
    >
      <div className="agent-surface" data-testid="agent-workbench">
        <header className="grid gap-2">
          <h1 className="text-2xl font-semibold tracking-tight">
            {tc(locale, "agentWorkbench.title")}
          </h1>
          <p className="max-w-prose text-sm text-muted-foreground">
            {tc(locale, "agentWorkbench.lede")}
          </p>
        </header>

        <Tabs activationMode="manual" value={tab} dir={locale === "he" ? "rtl" : "ltr"} onValueChange={goToTab}>
          <TabsList variant="line" aria-label={tc(locale, "agentWorkbench.title")} className="agent-tabs">
            <TabsTrigger data-agent-tab="overview" value="overview" className="min-h-11 sm:min-h-8">
              {tc(locale, "agentWorkbench.tabOverview")}
            </TabsTrigger>
            <TabsTrigger data-agent-tab="discover" value="discover" className="min-h-11 sm:min-h-8">
              {tc(locale, "agentWorkbench.tabDiscover")}
            </TabsTrigger>
            <TabsTrigger data-agent-tab="collect" value="collect" className="min-h-11 sm:min-h-8">
              {tc(locale, "agentWorkbench.tabCollect")}
            </TabsTrigger>
            <TabsTrigger data-agent-tab="match" value="match" className="min-h-11 sm:min-h-8">
              {tc(locale, "agentWorkbench.tabMatch")}
            </TabsTrigger>
            <TabsTrigger data-agent-tab="data" value="data" className="min-h-11 sm:min-h-8">
              {tc(locale, "agentWorkbench.tabData")}
            </TabsTrigger>
          </TabsList>

          <TabsContent value="overview" className="mt-4">
            <Card data-testid="agent-workbench-overview">
              <CardHeader>
                <CardTitle>
                  <h2 className="text-base font-semibold">
                    {tc(locale, "agentWorkbench.overview.title")}
                  </h2>
                </CardTitle>
                <CardDescription>
                  {tc(locale, "agentWorkbench.overview.description")}
                </CardDescription>
              </CardHeader>
              <CardContent className="grid gap-4">
                {error ? (
                  <div className="grid gap-3" role="alert" data-testid="agent-workbench-error">
                    <p className="flex items-center gap-1.5 text-sm text-destructive">
                      <CircleAlert className="size-4" aria-hidden />
                      {tc(locale, "agentWorkbench.statsError")}
                    </p>
                    <div>
                      <Button
                        variant="outline"
                        className="min-h-11 sm:min-h-8"
                        onClick={() => {
                          setError(false);
                          setData(null);
                          setVersion((value) => value + 1);
                        }}
                      >
                        <RefreshCw aria-hidden />
                        {tc(locale, "agentWorkbench.retry")}
                      </Button>
                    </div>
                  </div>
                ) : null}

                {!error && !data ? (
                  <div className="grid gap-3" role="status" aria-busy="true" aria-live="polite">
                    <Skeleton className="h-24 w-full" />
                  </div>
                ) : null}

                {data ? (
                  <>
                    {guidedSummary ? (
                      <p className="text-sm text-muted-foreground" data-testid="agent-workbench-guided">
                        {tc(locale, "agentWorkbench.guidedSummary", { summary: guidedSummary })}
                      </p>
                    ) : null}

                    <ol className="agent-stages">
                      {stages.map((stage) => {
                        const state = stageState(locale, stage.state);
                        const Icon = stage.icon;
                        const inner = (
                          <>
                            <span className="flex items-center gap-2 text-sm font-medium">
                              <Icon className="size-4" aria-hidden />
                              {stage.title}
                            </span>
                            <span className="agent-stage-detail">{stage.detail}</span>
                            {stage.id !== "discover" ? (
                              <Badge variant={state.variant}>{state.label}</Badge>
                            ) : null}
                            <ChevronRight className="agent-chevron rtl:rotate-180" aria-hidden />
                          </>
                        );
                        return (
                          <li
                            key={stage.id}
                            data-stage={stage.id}
                            data-state={stage.state}
                          >
                            {stage.tab ? (
                              <Button
                                variant="ghost"
                                type="button"
                                className="agent-stage"
                                onClick={(event) => {
                                  const tabs = event.currentTarget.closest('[data-slot="tabs"]');
                                  const next = stage.tab;
                                  if (!next) return;
                                  goToTab(next);
                                  // The overview shortcut unmounts with its panel.
                                  tabs?.querySelector<HTMLElement>(`[data-agent-tab="${next}"]`)?.focus();
                                }}
                                aria-label={`${stage.title} — ${stage.detail}`}
                              >
                                {inner}
                              </Button>
                            ) : stage.href ? (
                              <Link
                                href={stage.href}
                                className="agent-stage"
                                aria-label={`${stage.title} — ${stage.detail}`}
                              >
                                {inner}
                              </Link>
                            ) : (
                              inner
                            )}
                          </li>
                        );
                      })}
                    </ol>

                    <Button
                      variant="ghost"
                      className="justify-self-start"
                      data-testid="agent-workbench-companies"
                      onClick={(event) => {
                        const tabs = event.currentTarget.closest('[data-slot="tabs"]');
                        goToTab("data");
                        tabs?.querySelector<HTMLElement>('[data-agent-tab="data"]')?.focus();
                      }}
                    >
                      <Building2 aria-hidden />
                      {tc(locale, "agentWorkbench.companies", { count: formatNumber(locale, data.companies) })}
                      <ChevronRight className="rtl:rotate-180" aria-hidden />
                    </Button>
                  </>
                ) : null}
              </CardContent>
            </Card>
          </TabsContent>

          <TabsContent value="discover" className="mt-4">
            <DiscoveryPage locale={locale} embedded />
          </TabsContent>

          <TabsContent value="collect" className="mt-4">
            <IngestPage locale={locale} embedded />
          </TabsContent>

          <TabsContent value="match" className="mt-4">
            <ScorePage locale={locale} embedded />
          </TabsContent>

          <TabsContent value="data" className="mt-4">
            <AgentDataPage locale={locale} embedded />
          </TabsContent>
        </Tabs>

      </div>
    </AppShell>
  );
}
