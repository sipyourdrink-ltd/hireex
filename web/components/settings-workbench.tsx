"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { Activity, BriefcaseBusiness, CircleAlert, CircleCheck, Cpu, FileUp, Layers, Pencil, RefreshCw, RotateCcw, Save, Search, SlidersHorizontal, Undo2, UserRound, Workflow, X } from "lucide-react";

import laneCopy from "@/messages/lanes/settings.json";
import onboardingPathCopy from "@/messages/lanes/onboarding-path.json";

import { AppShell } from "@/components/app-shell";
import { ProjectCredit } from "@/components/profile-help";
import { AppleModelStatus, localAiCopy, OllamaModelFields } from "@/components/local-ai-settings";
import { ExperienceSwitch } from "@/components/experience-switch";
import { CompanyPack } from "@/components/company-pack";
import { SettingsLocalRegistry } from "@/components/local-registry";
import { PackSubscriptionPanel } from "@/components/pack-subscription";
import { experienceCopy } from "@/lib/experience";
import { useExperience } from "@/lib/use-experience";
import { Badge } from "@/components/ui/badge";
import { Checkbox } from "@/components/ui/checkbox";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { formatNumber, localePath, t, type Locale, type MessageValues } from "@/i18n";
import { useAccount } from "@/lib/account";
import { API_BASE } from "@/lib/api-base";
import { MAX_BOARD_TOKENS, registryPlan, type RegistryAccepts, type RegistryEntry } from "@/lib/local-registry";
import { getOnboardingStatus, type OnboardingStatus } from "@/lib/onboarding";

const DEFAULT_OWN_KEY_MODEL = "deepseek/deepseek-v4.1-flash-1017";
const DEFAULT_LOCAL_MODEL = "qwen2.5:1.5b-instruct";
const APPLE_MODEL = "apple-foundation-model";
const MIN_THRESHOLD = 0.97;
const DEFAULT_THRESHOLD = 0.97;
const MAX_FOLLOWED_COMPANIES = 3;
const MAX_FOLLOWED_KEYWORDS = 5;
const MAX_SCORE_LIMIT = 1000;
const DEFAULT_SCORE_LIMIT = 20;
const BOARD_TOKEN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$/;
const PROVIDERS = [
  "none",
  "own_key",
  "local",
  "openai_compatible",
  "anthropic_compatible",
  "huggingface",
  "cloudflare_workers_ai",
  "apple_local",
] as const;
const CUSTOM_PROVIDERS = ["openai_compatible", "anthropic_compatible"] as const;
const REMOTE_PROVIDERS: readonly Provider[] = ["own_key", "openai_compatible", "anthropic_compatible", "huggingface", "cloudflare_workers_ai"];
const REASONING = ["off", "low", "medium", "high"] as const;
const TABS = ["ai", "sources", "preferences", "automation", "profile"] as const;

type Provider = (typeof PROVIDERS)[number];
type Reasoning = (typeof REASONING)[number];
type TabId = (typeof TABS)[number];
type LaneKey = keyof (typeof laneCopy)["en"];
type StartCopyKey = keyof (typeof onboardingPathCopy)["en"];
const OPENROUTER_KEYS_PAGE =
  "https://openrouter.ai/sign-in?redirect_url=%2Fworkspace-redirect%2Fkeys";

/**
 * New copy ships in a lane catalog until the coordinator merges it into
 * messages/{en,ru,he}.json; this reads the lane directly so nothing is missing.
 */
function tc(locale: Locale, key: LaneKey, values: MessageValues = {}): string {
  const catalog = laneCopy[locale] as Partial<Record<LaneKey, string>>;
  const template = catalog[key] ?? laneCopy.en[key];
  return template.replace(/\{(\w+)\}/g, (_match, name: string) =>
    String(values[name] ?? ""),
  );
}

function tp(locale: Locale, key: StartCopyKey, values: MessageValues = {}): string {
  const catalog = onboardingPathCopy[locale] as Partial<Record<StartCopyKey, string>>;
  const template = catalog[key] ?? onboardingPathCopy.en[key];
  return template.replace(/\{(\w+)\}/g, (_match, name: string) =>
    String(values[name] ?? ""),
  );
}

type BoardIssue =
  | { kind: "tooMany" }
  | { kind: "invalid"; tokens: string[] }
  | { kind: "duplicate"; tokens: string[] };

function boardIssues(tokens: string[], source: SourceState): BoardIssue | null {
  if (tokens.length > MAX_BOARD_TOKENS) {
    return { kind: "tooMany" };
  }
  const invalid = tokens.filter((token) => {
    if (source.boardKind === "feed") {
      try {
        const url = new URL(token);
        return url.protocol !== "https:" || Boolean(url.username || url.password || url.hash);
      } catch { return true; }
    }
    try {
      const pattern = source.slugPattern ? new RegExp(`^(?:${source.slugPattern})$`) : BOARD_TOKEN;
      return !pattern.test(token);
    } catch { return true; }
  });
  if (invalid.length > 0) {
    return { kind: "invalid", tokens: invalid };
  }
  const duplicate = [...new Set(tokens.filter((token, index) => tokens.indexOf(token) !== index))];
  if (duplicate.length > 0) {
    return { kind: "duplicate", tokens: duplicate };
  }
  return null;
}

function boardLabel(locale: Locale, source: SourceState): string {
  return source.boardKind === "feed" ? tc(locale, "settings.feedLabel") : t(locale, "settings.boardsLabel");
}

function boardIssueMessage(locale: Locale, issue: BoardIssue, source: SourceState): string {
  if (issue.kind === "tooMany") {
    return tc(locale, "settings.boardsTooMany", { max: MAX_BOARD_TOKENS });
  }
  const tokens = issue.tokens.join(", ");
  return issue.kind === "invalid"
    ? tc(locale, source.boardKind === "feed" ? "settings.feedInvalid" : "settings.boardsInvalid", { tokens })
    : tc(locale, "settings.boardsDuplicate", { tokens });
}

type SearchEntry = {
  id: string;
  tab: TabId;
  label: string;
  keywords: string;
};

type LlmSettings = {
  provider: Provider;
  model: string | null;
  local_base_url: string | null;
  custom_base_url: string | null;
  cloudflare_account_id: string | null;
  num_ctx: number;
  reasoning: Reasoning;
  api_key_configured: boolean;
  updated_at: string | null;
};

type UserSettings = {
  sources: Record<string, boolean>;
  source_boards: Record<string, string[]>;
  dedup_threshold: number;
  followed_companies: string[];
  followed_keywords: string[];
  blocked_companies: string[];
  auto_pipeline: boolean;
  score_limit: number;
};

type ScoringStatus = {
  auto_pipeline: boolean;
  score_limit: number;
  unscored_backlog: number;
  last_match: Record<string, unknown> | null;
  skipped_reasons: Record<string, number>;
};

type ScoringStatusView =
  | { kind: "loading" }
  | { kind: "loaded"; status: ScoringStatus }
  | { kind: "error" };

type SourceState = {
  id: string;
  label: string;
  available: boolean;
  enabled: boolean;
  description: string;
  reason: string | null;
  enabledByDefault: boolean;
  restingUntil: string | null;
  slugPattern: string | null;
  boardKind: "none" | "slug" | "feed";
};

type SectionStatus =
  | { kind: "idle" }
  | { kind: "saving" }
  | { kind: "saved" }
  | { kind: "error"; status: number; detail?: string; retry?: () => void };

type TestStatus =
  | { kind: "idle" }
  | { kind: "running" }
  | { kind: "ok"; latencyMs: number }
  | { kind: "error"; status: number; detail?: string };

type AiForm = {
  provider: Provider;
  model: string;
  localBaseUrl: string;
  customBaseUrl: string;
  cloudflareAccountId: string;
  reasoning: Reasoning;
  apiKey: string;
};

type RecommendedModel = {
  id: string;
  context_length: number;
};

type KeyAllowance = {
  configured: boolean;
  checked: boolean;
  status: "ok" | "unauthorized" | "unreachable" | "not_configured";
  limit_usd: number | null;
  limit_remaining_usd: number | null;
  requests_today: number;
  requests_per_minute: number;
  is_free_tier: boolean | null;
};

type Recommendation = {
  models: RecommendedModel[];
  recommended_model: string | null;
  key: KeyAllowance;
};

type StartStatus =
  | { kind: "idle" }
  | { kind: "checking" }
  | { kind: "invalid" }
  | { kind: "error"; reason: "save" | "network" }
  | { kind: "ready"; catalog: boolean };

type PreferencesForm = {
  followedCompanies: string;
  followedKeywords: string;
  blockedCompanies: string;
  threshold: string;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isAbort(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

function isProvider(value: unknown): value is Provider {
  return typeof value === "string" && (PROVIDERS as readonly string[]).includes(value);
}

function isReasoning(value: unknown): value is Reasoning {
  return typeof value === "string" && (REASONING as readonly string[]).includes(value);
}

function stringList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((entry): entry is string => typeof entry === "string") : [];
}

function parseLlm(body: unknown): LlmSettings | null {
  if (
    !isRecord(body) ||
    !isProvider(body.provider) ||
    !isReasoning(body.reasoning) ||
    typeof body.num_ctx !== "number" ||
    typeof body.api_key_configured !== "boolean"
  ) {
    return null;
  }
  return {
    provider: body.provider,
    model: typeof body.model === "string" ? body.model : null,
    local_base_url: typeof body.local_base_url === "string" ? body.local_base_url : null,
    custom_base_url: typeof body.custom_base_url === "string" ? body.custom_base_url : null,
    cloudflare_account_id: typeof body.cloudflare_account_id === "string" ? body.cloudflare_account_id : null,
    num_ctx: body.num_ctx,
    reasoning: body.reasoning,
    api_key_configured: body.api_key_configured,
    updated_at: typeof body.updated_at === "string" ? body.updated_at : null,
  };
}

function parseSettings(body: unknown): UserSettings | null {
  if (
    !isRecord(body) ||
    !isRecord(body.sources) ||
    typeof body.dedup_threshold !== "number" ||
    typeof body.auto_pipeline !== "boolean"
  ) {
    return null;
  }
  const sources: Record<string, boolean> = {};
  for (const [key, value] of Object.entries(body.sources)) {
    if (typeof value === "boolean") {
      sources[key] = value;
    }
  }
  const boards = isRecord(body.source_boards) ? body.source_boards : {};
  return {
    sources,
    source_boards: Object.fromEntries(Object.entries(boards).map(([key, value]) => [key, stringList(value)])),
    dedup_threshold: body.dedup_threshold,
    followed_companies: stringList(body.followed_companies),
    followed_keywords: stringList(body.followed_keywords),
    blocked_companies: stringList(body.blocked_companies),
    auto_pipeline: body.auto_pipeline,
    score_limit:
      typeof body.score_limit === "number" &&
      Number.isInteger(body.score_limit) &&
      body.score_limit >= 0 &&
      body.score_limit <= MAX_SCORE_LIMIT
        ? body.score_limit
        : DEFAULT_SCORE_LIMIT,
  };
}

function parseScoringStatus(body: unknown): ScoringStatus | null {
  if (
    !isRecord(body) ||
    typeof body.auto_pipeline !== "boolean" ||
    typeof body.score_limit !== "number" ||
    typeof body.unscored_backlog !== "number"
  ) {
    return null;
  }
  const skippedReasons: Record<string, number> = {};
  if (isRecord(body.skipped_reasons)) {
    for (const [key, value] of Object.entries(body.skipped_reasons)) {
      if (typeof value === "number" && Number.isFinite(value)) {
        skippedReasons[key] = value;
      }
    }
  }
  return {
    auto_pipeline: body.auto_pipeline,
    score_limit: body.score_limit,
    unscored_backlog: body.unscored_backlog,
    last_match: isRecord(body.last_match) ? body.last_match : null,
    skipped_reasons: skippedReasons,
  };
}

function finiteNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function parseRecommendation(body: unknown): Recommendation | null {
  if (!isRecord(body) || !Array.isArray(body.models) || !isRecord(body.key)) {
    return null;
  }
  const models: RecommendedModel[] = [];
  for (const entry of body.models) {
    if (
      !isRecord(entry) ||
      typeof entry.id !== "string" ||
      typeof entry.context_length !== "number"
    ) {
      return null;
    }
    models.push({ id: entry.id, context_length: entry.context_length });
  }
  const key = body.key;
  const status = key.status;
  if (
    status !== "ok" &&
    status !== "unauthorized" &&
    status !== "unreachable" &&
    status !== "not_configured"
  ) {
    return null;
  }
  return {
    models,
    recommended_model: typeof body.recommended_model === "string" ? body.recommended_model : null,
    key: {
      configured: key.configured === true,
      checked: key.checked === true,
      status,
      limit_usd: finiteNumber(key.limit_usd),
      limit_remaining_usd: finiteNumber(key.limit_remaining_usd),
      requests_today: typeof key.requests_today === "number" ? key.requests_today : 50,
      requests_per_minute:
        typeof key.requests_per_minute === "number" ? key.requests_per_minute : 20,
      is_free_tier: typeof key.is_free_tier === "boolean" ? key.is_free_tier : null,
    },
  };
}

function parseSources(body: unknown): SourceState[] | null {  if (!Array.isArray(body)) {
    return null;
  }
  const sources: SourceState[] = [];
  for (const entry of body) {
    if (
      !isRecord(entry) ||
      typeof entry.id !== "string" ||
      typeof entry.label !== "string" ||
      typeof entry.available !== "boolean" ||
      typeof entry.enabled !== "boolean"
    ) {
      return null;
    }
    sources.push({
      id: entry.id,
      label: entry.label,
      available: entry.available,
      enabled: entry.enabled,
      description: typeof entry.description === "string" ? entry.description : "",
      reason: typeof entry.reason === "string" ? entry.reason : null,
      enabledByDefault: entry.enabled_by_default === true,
      restingUntil: typeof entry.resting_until === "string" ? entry.resting_until : null,
      slugPattern: typeof entry.slug_pattern === "string" ? entry.slug_pattern : null,
      boardKind: entry.board_kind === "feed" ? "feed" : entry.board_kind === "slug" || typeof entry.slug_pattern === "string" ? "slug" : "none",
    });
  }
  return sources;
}

async function readJson(response: Response): Promise<unknown> {
  try {
    return await response.json();
  } catch {
    return null;
  }
}

async function request(path: string, init: RequestInit): Promise<{ response: Response; body: unknown }> {
  const response = await fetch(`${API_BASE}${path}`, {
    cache: "no-store",
    ...init,
  });
  return { response, body: await readJson(response) };
}

function toAiForm(view: LlmSettings): AiForm {
  return {
    provider: view.provider,
    model: view.provider === "apple_local" ? APPLE_MODEL : view.model ?? (view.provider === "own_key" ? DEFAULT_OWN_KEY_MODEL : ""),
    localBaseUrl: view.local_base_url ?? "",
    customBaseUrl: view.custom_base_url ?? "",
    cloudflareAccountId: view.cloudflare_account_id ?? "",
    reasoning: view.provider === "own_key" ? view.reasoning : "off",
    apiKey: "",
  };
}

function boardTokens(value: string, source?: SourceState): string[] {
  return value
    .split(source?.boardKind === "slug" ? /[\s,]+/ : /\r?\n/)
    .map((token) => token.trim())
    .filter(Boolean);
}

function toBoardForm(settings: UserSettings, sources: SourceState[] | null): Record<string, string> {
  return Object.fromEntries(Object.entries(settings.source_boards).map(([key, tokens]) => [
    key,
    tokens.join(sources?.find((source) => source.id === key)?.boardKind === "slug" ? ", " : "\n"),
  ]));
}

type BoardEditor = {
  drafts: Record<string, string>;
  baseline: UserSettings["source_boards"];
  stagedBoards: Record<string, string[]>;
};

function boardEditorFor(settings: UserSettings, sources: SourceState[] | null): BoardEditor {
  return { drafts: toBoardForm(settings, sources), baseline: settings.source_boards, stagedBoards: {} };
}

function registryBoardsFor(drafts: BoardEditor["drafts"], sources: SourceState[] | null) {
  return Object.fromEntries((sources ?? []).map((source) => [
    source.id, boardTokens(drafts[source.id] ?? "", source),
  ]));
}

function rebaseBoardDrafts(
  editor: BoardEditor, next: UserSettings, sources: SourceState[] | null,
): BoardEditor {
  const rebased = toBoardForm(next, sources);
  const stagedBoards: BoardEditor["stagedBoards"] = {};
  for (const [key, draft] of Object.entries(editor.drafts)) {
    const source = sources?.find((item) => item.id === key);
    const original = editor.baseline[key] ?? [];
    const edited = boardTokens(draft, source);
    if (JSON.stringify(edited) === JSON.stringify(original)) continue;
    const latest = next.source_boards[key] ?? [];
    stagedBoards[key] = (editor.stagedBoards[key] ?? [])
      .filter((token) => edited.includes(token) && !latest.includes(token));
    if (JSON.stringify(latest) === JSON.stringify(original)) {
      rebased[key] = draft;
      continue;
    }
    const carried = latest.filter((token) => !original.includes(token) || edited.includes(token));
    const additions = edited.filter((token) => !original.includes(token) && !latest.includes(token));
    rebased[key] = [...carried, ...additions].join(source?.boardKind === "slug" ? ", " : "\n");
  }
  return { drafts: rebased, baseline: next.source_boards, stagedBoards };
}

function toPreferencesForm(settings: UserSettings): PreferencesForm {
  return {
    followedCompanies: settings.followed_companies.join(", "),
    followedKeywords: settings.followed_keywords.join(", "),
    blockedCompanies: settings.blocked_companies.join(", "),
    threshold: String(settings.dedup_threshold),
  };
}

function splitList(value: string): string[] {
  return value
    .split(/[,\n]/)
    .map((entry) => entry.trim())
    .filter(Boolean);
}

function initialTab(): TabId {
  if (typeof window === "undefined") {
    return "ai";
  }
  const requested = new URLSearchParams(window.location.search).get("tab");
  return requested && (TABS as readonly string[]).includes(requested) ? (requested as TabId) : "ai";
}

function StatusLine({
  locale,
  status,
}: {
  locale: Locale;
  status: SectionStatus;
}) {
  if (status.kind === "saving") {
    return (
      <p className="text-sm text-muted-foreground" role="status" aria-live="polite">
        {t(locale, "settings.saving")}
      </p>
    );
  }
  if (status.kind === "saved") {
    return (
      <p className="flex items-center gap-1.5 text-sm" role="status" aria-live="polite">
        <CircleCheck className="size-4" aria-hidden />
        {t(locale, "settings.saved")}
      </p>
    );
  }
  if (status.kind === "error") {
    return (
      <p className="flex items-center gap-1.5 text-sm text-destructive" role="alert">
        <CircleAlert className="size-4" aria-hidden />
        {status.status === 422 || status.status === 409
          ? (status.detail ?? t(locale, "settings.invalid"))
          : t(locale, "settings.saveFailed")}
        {status.retry ? (
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={status.retry}
            className="ms-1 min-h-8"
          >
            {t(locale, "settings.retry")}
          </Button>
        ) : null}
      </p>
    );
  }
  return null;
}

export default function SettingsWorkbench({ locale }: { locale: Locale }) {
  const account = useAccount();
  const experience = useExperience();
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [reloadToken, setReloadToken] = useState(0);
  const [tab, setTab] = useState<TabId>(initialTab);

  const [llm, setLlm] = useState<LlmSettings | null>(null);
  const [aiForm, setAiForm] = useState<AiForm | null>(null);
  const providerDrafts = useRef<Partial<Record<Provider, AiForm>>>({});
  const [aiStatus, setAiStatus] = useState<SectionStatus>({ kind: "idle" });
  const [testStatus, setTestStatus] = useState<TestStatus>({ kind: "idle" });
  const [startKey, setStartKey] = useState("");
  const [startStatus, setStartStatus] = useState<StartStatus>({ kind: "idle" });
  const [recommendation, setRecommendation] = useState<Recommendation | null>(null);

  const [settings, setSettings] = useState<UserSettings | null>(null);
  const [sources, setSources] = useState<SourceState[] | null>(null);
  // Only queued choices may override the latest confirmed source flags.
  const [confirmedSources, setConfirmedSources] = useState<Record<string, boolean>>({});
  const [pendingToggles, setPendingToggles] = useState<{ id: string; checked: boolean }[]>([]);
  const sourceForm = { ...confirmedSources };
  for (const { id, checked } of pendingToggles) sourceForm[id] = checked;
  const [boardEditor, setBoardEditor] = useState<BoardEditor>({ drafts: {}, baseline: {}, stagedBoards: {} });
  const boardForm = boardEditor.drafts;
  const [sourcesStatus, setSourcesStatus] = useState<SectionStatus>({ kind: "idle" });
  // Editing can clear the status line while a write is still in progress.
  const [savingBoards, setSavingBoards] = useState(false);
  const sourceWritePending = savingBoards || pendingToggles.length > 0;
  const [sourceUnconfirmed, setSourceUnconfirmed] = useState(false);
  const ingestPending = useRef(false);
  const [ingestStatus, setIngestStatus] = useState<
    | { kind: "idle" }
    | { kind: "running" }
    | { kind: "done"; accepted: number; duplicates: number; failures: number }
    | { kind: "error"; status: number }
  >({ kind: "idle" });
  const [airtableCsv, setAirtableCsv] = useState("");
  const [airtableStatus, setAirtableStatus] = useState<
    | { kind: "idle" }
    | { kind: "running" }
    | { kind: "done"; accepted: number; duplicates: number; failures: number }
    | { kind: "error"; status: number }
  >({ kind: "idle" });

  const [preferencesForm, setPreferencesForm] = useState<PreferencesForm | null>(null);
  const [preferencesStatus, setPreferencesStatus] = useState<SectionStatus>({ kind: "idle" });

  const [automationForm, setAutomationForm] = useState<boolean | null>(null);
  const [scoreLimitForm, setScoreLimitForm] = useState<string | null>(null);
  const [scoreLimitInvalid, setScoreLimitInvalid] = useState(false);
  const [scoringView, setScoringView] = useState<ScoringStatusView>({ kind: "loading" });
  const [automationStatus, setAutomationStatus] = useState<SectionStatus>({ kind: "idle" });
  // Optimistic-toggle snapshots for rollback: the last value before the pending
  // write. A failed write restores these and offers a one-click retry.
  const sourcesTitle = useRef<HTMLDivElement>(null);
  const focusBoard = useRef<string | null>(null);
  useLayoutEffect(() => {
    const provider = focusBoard.current;
    if (!provider) return;
    focusBoard.current = null;
    const target = document.getElementById("boards-" + provider);
    (target ?? sourcesTitle.current)?.focus();
  }, [boardEditor]);
  const pendingAutomation = useRef<boolean | null>(null);
  const pendingScoreLimit = useRef<number | null>(null);

  // Serialized, cancelable writer for low-risk PUT /api/settings fields.
  // The chain guarantees at most one write in flight; a queued write aborts the
  // previous request so a stale response can never apply. AI/secret fields go
  // through /llm/settings and are never autosaved (explicit Save + Test only).
  const settingsQueue = useRef<Promise<unknown>>(Promise.resolve());
  const settingsController = useRef<AbortController | null>(null);
  const settingsSeq = useRef(0);
  const enqueueSettings = <T,>(job: (signal: AbortSignal) => Promise<T>): Promise<T> => {
    const seq = (settingsSeq.current += 1);
    const run = settingsQueue.current.then(() => {
      settingsController.current?.abort();
      const controller = new AbortController();
      settingsController.current = controller;
      return job(controller.signal);
    });
    settingsQueue.current = run.catch(() => undefined);
    return run.then(
      (value) => {
        if (seq !== settingsSeq.current) throw new DOMException("superseded", "AbortError");
        return value;
      },
      (error) => {
        if (seq !== settingsSeq.current && !isAbort(error)) {
          throw new DOMException("superseded", "AbortError");
        }
        throw error;
      },
    );
  };

  const [query, setQuery] = useState("");
  const [hit, setHit] = useState<string | null>(null);
  const [resetOpen, setResetOpen] = useState(false);
  const [resetStatus, setResetStatus] = useState<SectionStatus>({ kind: "idle" });

  const [onboarding, setOnboarding] = useState<OnboardingStatus | null>(null);
  const [onboardingFailed, setOnboardingFailed] = useState(false);

  useEffect(() => {
    const frame = requestAnimationFrame(() => {
      const next = initialTab();
      if (next !== "ai") {
        setTab(next);
      }
    });
    return () => cancelAnimationFrame(frame);
  }, []);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();

    const json = (path: string) =>
      fetch(`${API_BASE}${path}`, { cache: "no-store", signal: controller.signal }).then(
        async (response) => ({ ok: response.ok, body: await readJson(response) }),
      );

    Promise.all([json("/llm/settings"), json("/settings"), json("/sources")])
      .then(([llmResult, settingsResult, sourcesResult]) => {
        if (cancelled) {
          return;
        }
        const nextLlm = llmResult.ok ? parseLlm(llmResult.body) : null;
        const nextSettings = settingsResult.ok ? parseSettings(settingsResult.body) : null;
        const nextSources = sourcesResult.ok ? parseSources(sourcesResult.body) : null;
        if (!nextLlm || !nextSettings || !nextSources) {
          setLoadError(true);
          setLoading(false);
          return;
        }
        setLlm(nextLlm);
        providerDrafts.current = {};
        setAiForm(toAiForm(nextLlm));
        setSettings(nextSettings);
        setPreferencesForm(toPreferencesForm(nextSettings));
        setAutomationForm(nextSettings.auto_pipeline);
        setScoreLimitForm(String(nextSettings.score_limit));
        setSources(nextSources);
        const flags = { ...nextSettings.sources };
        for (const source of nextSources) {
          flags[source.id] = source.enabled;
        }
        setConfirmedSources(flags);
        setBoardEditor(boardEditorFor(nextSettings, nextSources));
        setLoading(false);
      })
      .catch((error: unknown) => {
        if (cancelled || isAbort(error)) {
          return;
        }
        setLoadError(true);
        setLoading(false);
      });

    getOnboardingStatus(controller.signal)
      .then((next) => {
        if (!cancelled) {
          setOnboarding(next);
        }
      })
      .catch((error: unknown) => {
        if (cancelled || isAbort(error)) {
          return;
        }
        setOnboardingFailed(true);
      });

    // Scoring status is non-blocking: its failure never fails the settings load.
    // The initial "loading" state is declared above; the effect body itself
    // must not set state synchronously (react-hooks/set-state-in-effect).
    json("/jobs/scoring/status")
      .then(({ ok, body }) => {
        if (cancelled) return;
        const parsed = ok ? parseScoringStatus(body) : null;
        setScoringView(parsed ? { kind: "loaded", status: parsed } : { kind: "error" });
      })
      .catch((error: unknown) => {
        if (!cancelled && !isAbort(error)) {
          setScoringView({ kind: "error" });
        }
      });

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [reloadToken]);

  const aiDirty = useMemo(() => {
    if (!llm || !aiForm) {
      return false;
    }
    return (
      aiForm.provider !== llm.provider ||
      aiForm.model.trim() !== (llm.model ?? "") ||
      aiForm.localBaseUrl.trim() !== (llm.local_base_url ?? "") ||
      aiForm.customBaseUrl.trim() !== (llm.custom_base_url ?? "") ||
      aiForm.cloudflareAccountId.trim() !== (llm.cloudflare_account_id ?? "") ||
      aiForm.reasoning !== llm.reasoning ||
      aiForm.apiKey.length > 0
    );
  }, [aiForm, llm]);

  const boardsDirty = useMemo(() => {
    if (!settings) {
      return false;
    }
    return Object.keys({ ...boardEditor.baseline, ...boardForm }).some(
      (key) =>
        JSON.stringify(boardTokens(boardForm[key] ?? "", sources?.find((source) => source.id === key))) !==
        JSON.stringify(boardEditor.baseline[key] ?? []),
    );
  }, [boardEditor.baseline, boardForm, settings, sources]);

  const preferencesDirty = useMemo(() => {
    if (!settings || !preferencesForm) {
      return false;
    }
    const snapshot = toPreferencesForm(settings);
    return (
      snapshot.followedCompanies !== preferencesForm.followedCompanies ||
      snapshot.followedKeywords !== preferencesForm.followedKeywords ||
      snapshot.blockedCompanies !== preferencesForm.blockedCompanies ||
      snapshot.threshold !== preferencesForm.threshold
    );
  }, [settings, preferencesForm]);

  // Autosave-eligible: source toggles and the automation switch save on change;
  // Preferences text fields save on blur; board tokens stay explicit because
  // they are bulk edited and validated as a set, and AI/provider/model/reasoning/
  // API key stay explicit (paid/secret) with Test. Revert is kept for boards only.
  const sourcesDirty = boardsDirty;

  const boardIssueByKey = useMemo(() => {
    const issues: Record<string, BoardIssue | null> = {};
    for (const source of sources ?? []) {
      if (source.boardKind !== "none") issues[source.id] = boardIssues(boardTokens(boardForm[source.id] ?? "", source), source);
    }
    return issues;
  }, [boardForm, sources]);

  const boardsInvalid = Object.values(boardIssueByKey).some((issue) => issue !== null);
  const boardIssueFor = (id: string): BoardIssue | null => boardIssueByKey[id] ?? null;
  const registryDraftBoards = useMemo(() => registryBoardsFor(boardForm, sources), [boardForm, sources]);
  const registryAccepts: RegistryAccepts = (entry, provider) => {
    const source = sources?.find((item) => item.id === provider);
    return Boolean(source?.available && source.boardKind === "slug" && !boardIssues([entry.board], source));
  };

  const tabLabel = (value: TabId): string => {
    const keys = {
      ai: "settings.tabAi",
      sources: "settings.tabSources",
      preferences: "settings.tabPreferences",
      automation: "settings.tabAutomation",
      profile: "settings.tabProfile",
    } as const;
    const key = keys[value];
    return key === "settings.tabAutomation" ? tc(locale, key) : t(locale, key);
  };

  const searchIndex = useMemo<SearchEntry[]>(() => {
    const entries: SearchEntry[] = [
      {
        id: "settings-provider",
        tab: "ai",
        label: t(locale, "settings.provider"),
        keywords: "model provider ai own key local ollama openrouter",
      },
      {
        id: "settings-model",
        tab: "ai",
        label: t(locale, "settings.model"),
        keywords: "model name deepseek scoring",
      },
      {
        id: "settings-local-url",
        tab: "ai",
        label: t(locale, "settings.localBaseUrl"),
        keywords: "local ollama url address endpoint",
      },
      {
        id: "settings-custom-url",
        tab: "ai",
        label: t(locale, "settings.customBaseUrl"),
        keywords: "custom openai anthropic base url endpoint compatible",
      },
      {
        id: "settings-local-setup",
        tab: "ai",
        label: t(locale, "settings.localSetupTitle"),
        keywords: "local ollama download recommended hardware memory disk",
      },
      {
        id: "settings-reasoning",
        tab: "ai",
        label: t(locale, "settings.reasoning"),
        keywords: "reasoning effort thinking",
      },
      {
        id: "settings-api-key",
        tab: "ai",
        label: t(locale, "settings.apiKey"),
        keywords: "api key secret token credential",
      },
      {
        id: "settings-auto-pipeline",
        tab: "automation",
        label: t(locale, "settings.autoPipeline"),
        keywords: "automatic pipeline automation auto_pipeline queue",
      },
      {
        id: "settings-score-limit",
        tab: "automation",
        label: tc(locale, "settings.scoreLimitLabel"),
        keywords: "score_limit jobs per run scored sweep unscored backlog sample",
      },
      {
        id: "settings-followed-companies",
        tab: "preferences",
        label: t(locale, "settings.followedCompanies"),
        keywords: "companies follow followed employers",
      },
      {
        id: "settings-followed-keywords",
        tab: "preferences",
        label: t(locale, "settings.followedKeywords"),
        keywords: "keywords follow followed roles",
      },
      {
        id: "settings-blocked-companies",
        tab: "preferences",
        label: t(locale, "settings.blockedCompanies"),
        keywords: "blocked companies hide exclude",
      },
      {
        id: "settings-threshold",
        tab: "preferences",
        label: t(locale, "settings.threshold"),
        keywords: "duplicate duplicates dedup similarity",
      },
    ];
    for (const source of sources ?? []) {
      entries.push({
        id: `source-${source.id}`,
        tab: "sources",
        label: `${source.label} — ${t(locale, "settings.sourcesTitle")}`,
        keywords: "source board enabled on off",
      });
      if (source.boardKind !== "none") {
        entries.push({
          id: `boards-${source.id}`,
          tab: "sources",
          label: `${source.label} — ${boardLabel(locale, source)}`,
          keywords: source.boardKind === "feed" ? "feed HTTPS URL" : "board ID token slug company",
        });
      }
    }
    return entries;
  }, [locale, sources]);

  const trimmedQuery = query.trim().toLowerCase();
  const searchResults = useMemo(
    () =>
      trimmedQuery.length === 0
        ? []
        : searchIndex.filter((entry) => {
            const haystack =
              `${entry.label} ${entry.keywords} ${tabLabel(entry.tab)}`.toLowerCase();
            return trimmedQuery
              .split(/\s+/)
              .every((token) => haystack.includes(token));
          }),
    // tabLabel reads only from `locale`
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [searchIndex, trimmedQuery],
  );

  const replaceUrl = (value: TabId) => {
    // Keep drafts and focus in this static document while switching panels.
    const url = new URL(window.location.href);
    url.searchParams.set("tab", value);
    window.history.replaceState(null, "", url);
  };

  const chooseResult = (entry: SearchEntry) => {
    setQuery("");
    setTab(entry.tab);
    setHit(entry.id);
    replaceUrl(entry.tab);
  };

  useEffect(() => {
    if (!hit) {
      return;
    }
    // Provider-specific fields and board inputs may be hidden until enabled.
    // Do not change the provider or enable a source on the user's behalf.
    const field = document.getElementById(hit === "settings-local-setup" ? "settings-local-url" : hit);
    const parent = hit.startsWith("boards-")
      ? document.getElementById(hit.replace(/^boards-/, "source-"))
      : hit.startsWith("settings-") ? document.getElementById("settings-provider") : null;
    const node = [field, parent, document.querySelector<HTMLElement>(".hx-settings [role=tab][aria-selected=true]")]
      .find((candidate) => candidate && !candidate.matches(":disabled"));
    node?.focus();
    node?.scrollIntoView?.({ block: "center" });
  }, [hit]);

  const checkStartKey = async () => {
    if (!aiForm) {
      return;
    }
    const key = startKey.trim();
    if (!key) {
      setStartStatus({ kind: "invalid" });
      return;
    }
    setStartStatus({ kind: "checking" });
    try {
      const saved = await request("/llm/settings", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          provider: "own_key",
          api_key: key,
          model: aiForm.model.trim() || DEFAULT_OWN_KEY_MODEL,
        }),
      });
      const view = saved.response.ok ? parseLlm(saved.body) : null;
      if (!view) {
        setStartStatus({ kind: "error", reason: "save" });
        return;
      }
      setStartKey("");

      let next = view;
      let rec: Recommendation | null = null;
      const answer = await request("/llm/recommend", { method: "GET" });
      if (answer.response.ok) {
        rec = parseRecommendation(answer.body);
      }
      if (rec?.recommended_model && rec.recommended_model !== view.model) {
        const applied = await request("/llm/settings", {
          method: "PUT",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ model: rec.recommended_model }),
        });
        const appliedView = applied.response.ok ? parseLlm(applied.body) : null;
        if (appliedView) {
          next = appliedView;
        }
      }
      setLlm(next);
      providerDrafts.current = {};
      setAiForm(toAiForm(next));
      setRecommendation(rec);
      setStartStatus({ kind: "ready", catalog: rec !== null });
    } catch {
      setStartStatus({ kind: "error", reason: "network" });
    }
  };

  const changeProvider = (provider: Provider) => {
    if (!aiForm || provider === aiForm.provider) return;
    providerDrafts.current[aiForm.provider] = { ...aiForm };
    const previous = providerDrafts.current[provider];
    setAiForm(previous ?? {
      provider,
      model: provider === "own_key" ? DEFAULT_OWN_KEY_MODEL : provider === "local" ? DEFAULT_LOCAL_MODEL : provider === "apple_local" ? APPLE_MODEL : "",
      localBaseUrl: provider === "local" ? "http://localhost:11434" : "",
      customBaseUrl: "",
      cloudflareAccountId: "",
      reasoning: "off",
      apiKey: "",
    });
    setAiStatus({ kind: "idle" });
    setTestStatus({ kind: "idle" });
  };

  const saveAi = async () => {
    if (!aiForm) {
      return;
    }
    setAiStatus({ kind: "saving" });
    setTestStatus({ kind: "idle" });
    const patch: Record<string, unknown> = {
      provider: aiForm.provider,
      reasoning: aiForm.provider === "own_key" ? aiForm.reasoning : "off",
      model: aiForm.provider === "apple_local" ? APPLE_MODEL : aiForm.model.trim() || null,
    };
    if (aiForm.provider === "local") {
      patch.local_base_url = aiForm.localBaseUrl.trim();
    }
    if ((CUSTOM_PROVIDERS as readonly string[]).includes(aiForm.provider)) {
      patch.custom_base_url = aiForm.customBaseUrl.trim();
    }
    if (aiForm.provider === "cloudflare_workers_ai") patch.cloudflare_account_id = aiForm.cloudflareAccountId.trim();
    if (REMOTE_PROVIDERS.includes(aiForm.provider) && aiForm.apiKey.trim()) {
      patch.api_key = aiForm.apiKey.trim();
    }
    try {
      const { response, body } = await request("/llm/settings", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(patch),
      });
      if (!response.ok) {
        const detail = isRecord(body) && typeof body.detail === "string" ? body.detail : null;
        setAiStatus({
          kind: "error",
          status: response.status,
          detail: detail ?? t(locale, "settings.saveFailed"),
        });
        return;
      }
      const next = parseLlm(body);
      if (!next) {
        setAiStatus({ kind: "error", status: 502 });
        return;
      }
      setLlm(next);
      providerDrafts.current = {};
      setAiForm(toAiForm(next));
      setAiStatus({ kind: "saved" });
    } catch {
      setAiStatus({ kind: "error", status: 0 });
    }
  };

  const testModel = async () => {
    setTestStatus({ kind: "running" });
    try {
      const { response, body } = await request("/llm/test", { method: "POST" });
      if (!response.ok) {
        const detail = isRecord(body) && typeof body.detail === "string" ? body.detail : null;
        setTestStatus({
          kind: "error",
          status: response.status,
          detail: detail ?? t(locale, "settings.testFailed"),
        });
        return;
      }
      const latency =
        isRecord(body) && typeof body.latency_ms === "number" ? body.latency_ms : null;
      setTestStatus(
        latency === null ? { kind: "error", status: 502 } : { kind: "ok", latencyMs: latency },
      );
    } catch {
      setTestStatus({ kind: "error", status: 0 });
    }
  };

  const acceptSettings = (next: UserSettings) => {
    setSettings(next);
    setConfirmedSources(next.sources);
    setBoardEditor((editor) => rebaseBoardDrafts(editor, next, sources));
  };

  const autosaveSourceToggle = (id: string, checked: boolean) => {
    if (savingBoards) return;
    const toggle = { id, checked };
    setPendingToggles((items) => [...items, toggle]);
    setSourcesStatus({ kind: "saving" });
    const payload = { [id]: checked };
    let confirmed = false;
    void enqueueSettings(async (signal) => {
      const { response, body } = await request("/settings", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ sources: payload }),
        signal,
      });
      if (!response.ok) {
        setSourcesStatus({
          kind: "error",
          status: response.status,
          retry: () => autosaveSourceToggle(id, checked),
        });
        return;
      }
      const parsed = parseSettings(body);
      if (!parsed) {
        setSourcesStatus({
          kind: "error",
          status: 502,
          retry: () => autosaveSourceToggle(id, checked),
        });
        return;
      }
      acceptSettings(parsed);
      confirmed = true;
      setSourcesStatus({ kind: "saved" });
    }).catch((error: unknown) => {
      if (isAbort(error)) return;
      setSourcesStatus({
        kind: "error",
        status: 0,
        retry: () => autosaveSourceToggle(id, checked),
      });
    }).finally(() => {
      setPendingToggles((items) => items.filter((item) => item !== toggle));
      setSourceUnconfirmed(!confirmed);
    });
  };

  const reloadSourceSettings = async () => {
    if (!settings || !sources) return;
    const { response, body } = await request("/settings", {});
    const next = response.ok ? parseSettings(body) : null;
    if (!next) throw new Error("Could not refresh sources");
    acceptSettings(next);
  };

  const stageRegistryBoards = (entries: readonly RegistryEntry[]) => {
    if (sourceWritePending) return;
    focusBoard.current = entries[0]?.provider ?? null;
    setBoardEditor((editor) => {
      const plan = registryPlan(entries, registryBoardsFor(editor.drafts, sources), registryAccepts);
      if (plan.status !== "ready") return editor;
      const drafts = { ...editor.drafts };
      const stagedBoards = { ...editor.stagedBoards };
      for (const [provider, additions] of Object.entries(plan.additions)) {
        drafts[provider] = [drafts[provider], ...additions].filter(Boolean).join(", ");
        const saved = editor.baseline[provider] ?? [];
        const pendingAdditions = additions.filter((token) => !saved.includes(token));
        stagedBoards[provider] = [...(stagedBoards[provider] ?? []), ...pendingAdditions];
      }
      return { ...editor, drafts, stagedBoards };
    });
    setSourcesStatus({ kind: "idle" });
  };

  const saveSources = async () => {
    if (sourceWritePending) return;
    if (boardsInvalid) {
      setSourcesStatus({ kind: "error", status: 422 });
      return;
    }
    setSourcesStatus({ kind: "saving" });
    let confirmed = false;
    setSavingBoards(true);
    try {
      const edits = Object.entries(boardForm)
        .map(([key, value]) => [key, boardTokens(value, sources?.find((source) => source.id === key))] as const)
        .filter(([key, tokens]) => JSON.stringify(tokens) !== JSON.stringify(boardEditor.baseline[key] ?? []));
      const { response, body } = await request("/settings", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          source_boards: Object.fromEntries(edits),
          source_board_baseline: Object.fromEntries(edits.map(([key]) => [key, boardEditor.baseline[key] ?? []])),
        }),
      });
      if (!response.ok) {
        if (response.status === 409) {
          await reloadSourceSettings().then(() => { confirmed = true; }).catch(() => undefined);
        }
        const detail = isRecord(body) && typeof body.detail === "string" ? body.detail : undefined;
        setSourcesStatus({ kind: "error", status: response.status, detail });
        return;
      }
      const next = parseSettings(body);
      if (!next) {
        setSourcesStatus({ kind: "error", status: 502 });
        return;
      }
      setSettings(next);
      setConfirmedSources(next.sources);
      setBoardEditor((editor) => editor === boardEditor
        ? boardEditorFor(next, sources) : rebaseBoardDrafts(editor, next, sources));
      confirmed = true;
      setSourcesStatus({ kind: "saved" });
    } catch {
      setSourcesStatus({ kind: "error", status: 0 });
    } finally {
      setSavingBoards(false);
      setSourceUnconfirmed(!confirmed);
    }
  };

  const fetchHint = sourceWritePending
    ? t(locale, "settings.saving")
    : sourcesDirty || boardsInvalid
      ? tc(locale, "settings.fetchDraft")
      : sourceUnconfirmed ? tc(locale, "settings.fetchUnconfirmed") : null;
  const fetchDisabled = fetchHint !== null || ingestStatus.kind === "running";

  const runIngest = async () => {
    if (fetchDisabled || ingestPending.current) return;
    ingestPending.current = true;
    setIngestStatus({ kind: "running" });
    try {
      const { response, body } = await request("/ingest/run", { method: "POST" });
      if (!response.ok || !isRecord(body)) {
        setIngestStatus({ kind: "error", status: response.status });
        return;
      }
      const failures = Array.isArray(body.failures) ? body.failures.length : 0;
      setIngestStatus({
        kind: "done",
        accepted: typeof body.accepted === "number" ? body.accepted : 0,
        duplicates: typeof body.exact_duplicates === "number" ? body.exact_duplicates : 0,
        failures,
      });
    } catch {
      setIngestStatus({ kind: "error", status: 0 });
    } finally {
      ingestPending.current = false;
    }
  };

  const importAirtableCsv = async () => {
    if (!airtableCsv.trim()) {
      setAirtableStatus({ kind: "error", status: 422 });
      return;
    }
    setAirtableStatus({ kind: "running" });
    try {
      const { response, body } = await request("/ingest/airtable-csv", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ csv: airtableCsv }),
      });
      if (!response.ok || !isRecord(body)) {
        setAirtableStatus({ kind: "error", status: response.status });
        return;
      }
      const failures = Array.isArray(body.failures) ? body.failures.length : 0;
      setAirtableStatus({
        kind: "done",
        accepted: typeof body.accepted === "number" ? body.accepted : 0,
        duplicates: typeof body.exact_duplicates === "number" ? body.exact_duplicates : 0,
        failures,
      });
    } catch {
      setAirtableStatus({ kind: "error", status: 0 });
    }
  };

  // Autosave for Preferences: triggered on blur, never on every keystroke.
  // The payload names only the four preference fields, so dirty AI fields,
  // sources, boards, and auto_pipeline can never be overwritten or echoed.
  const autosavePreferences = () => {
    if (!preferencesForm || !settings) {
      return;
    }
    if (!preferencesDirty) {
      return;
    }
    const threshold = Number(preferencesForm.threshold);
    if (
      !Number.isFinite(threshold) ||
      threshold < MIN_THRESHOLD ||
      threshold > 1 ||
      splitList(preferencesForm.followedCompanies).length > MAX_FOLLOWED_COMPANIES ||
      splitList(preferencesForm.followedKeywords).length > MAX_FOLLOWED_KEYWORDS
    ) {
      setPreferencesStatus({ kind: "error", status: 422 });
      return;
    }
    setPreferencesStatus({ kind: "saving" });
    const snapshot = { ...preferencesForm };
    void enqueueSettings(async (signal) => {
      const { response, body } = await request("/settings", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          followed_companies: splitList(snapshot.followedCompanies),
          followed_keywords: splitList(snapshot.followedKeywords),
          blocked_companies: splitList(snapshot.blockedCompanies),
          dedup_threshold: threshold,
        }),
        signal,
      });
      if (!response.ok) {
        setPreferencesStatus({
          kind: "error",
          status: response.status,
          retry: autosavePreferences,
        });
        return;
      }
      const next = parseSettings(body);
      if (!next) {
        setPreferencesStatus({ kind: "error", status: 502, retry: autosavePreferences });
        return;
      }
      acceptSettings(next);
      // Keep the user's in-flight typing; only the server baseline advances.
      setPreferencesStatus({ kind: "saved" });
    }).catch((error: unknown) => {
      if (isAbort(error)) return;
      setPreferencesStatus({ kind: "error", status: 0, retry: autosavePreferences });
    });
  };

  // Autosave for Automation: the master switch only. No second automation
  // setting is introduced, and no schedule is changed; the fresh server read
  // (parseSettings on the PUT response) stays authoritative.
  const autosaveAutomation = (checked: boolean) => {
    if (pendingAutomation.current === null && automationForm !== null) {
      pendingAutomation.current = automationForm;
    }
    setAutomationForm(checked);
    setAutomationStatus({ kind: "saving" });
    void enqueueSettings(async (signal) => {
      const { response, body } = await request("/settings", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ auto_pipeline: checked }),
        signal,
      });
      if (!response.ok) {
        setAutomationForm(pendingAutomation.current ?? !checked);
        setAutomationStatus({
          kind: "error",
          status: response.status,
          retry: () => autosaveAutomation(checked),
        });
        return;
      }
      const next = parseSettings(body);
      if (!next) {
        setAutomationForm(pendingAutomation.current ?? !checked);
        setAutomationStatus({
          kind: "error",
          status: 502,
          retry: () => autosaveAutomation(checked),
        });
        return;
      }
      acceptSettings(next);
      setAutomationForm(next.auto_pipeline);
      pendingAutomation.current = null;
      setAutomationStatus({ kind: "saved" });
    }).catch((error: unknown) => {
      if (isAbort(error)) return;
      setAutomationForm(pendingAutomation.current ?? !checked);
      setAutomationStatus({
        kind: "error",
        status: 0,
        retry: () => autosaveAutomation(checked),
      });
    });
  };

  // Autosave for the scoring limit: validated integer 0..1000, written on
  // blur only. 0 is truly unlimited (the backend batches in bounded chunks).
  // Like auto_pipeline it only ever writes score_limit, and it never calls
  // a paid model or triggers scoring — saving settings is not a sweep.
  const autosaveScoreLimit = () => {
    if (!settings || scoreLimitForm === null) {
      return;
    }
    const value = Number(scoreLimitForm.trim());
    if (
      scoreLimitForm.trim() === "" ||
      !Number.isInteger(value) ||
      value < 0 ||
      value > MAX_SCORE_LIMIT
    ) {
      setScoreLimitInvalid(true);
      return;
    }
    setScoreLimitInvalid(false);
    if (value === settings.score_limit && pendingScoreLimit.current === null) {
      return;
    }
    pendingScoreLimit.current = value;
    setAutomationStatus({ kind: "saving" });
    void enqueueSettings(async (signal) => {
      const { response, body } = await request("/settings", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ score_limit: value }),
        signal,
      });
      if (!response.ok) {
        setScoreLimitForm(String(pendingScoreLimit.current ?? settings.score_limit));
        setAutomationStatus({
          kind: "error",
          status: response.status,
          retry: autosaveScoreLimit,
        });
        return;
      }
      const next = parseSettings(body);
      if (!next) {
        setScoreLimitForm(String(pendingScoreLimit.current ?? settings.score_limit));
        setAutomationStatus({ kind: "error", status: 502, retry: autosaveScoreLimit });
        return;
      }
      acceptSettings(next);
      setScoreLimitForm(String(next.score_limit));
      pendingScoreLimit.current = null;
      setAutomationStatus({ kind: "saved" });
    }).catch((error: unknown) => {
      if (isAbort(error)) return;
      setScoreLimitForm(String(pendingScoreLimit.current ?? settings.score_limit));
      setAutomationStatus({ kind: "error", status: 0, retry: autosaveScoreLimit });
    });
  };

  const reloadScoring = () => {
    setScoringView({ kind: "loading" });
    void (async () => {
      try {
        const { response, body } = await request("/jobs/scoring/status", { method: "GET" });
        const parsed = response.ok ? parseScoringStatus(body) : null;
        setScoringView(parsed ? { kind: "loaded", status: parsed } : { kind: "error" });
      } catch {
        setScoringView({ kind: "error" });
      }
    })();
  };

  const confirmReset = async () => {
    const sourcesReset: Record<string, boolean> = {};
    for (const key of Object.keys(sourceForm)) {
      sourcesReset[key] = false;
    }
    setResetStatus({ kind: "saving" });
    try {
      const { response, body } = await request("/settings", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          sources: sourcesReset,
          source_boards: Object.fromEntries(Object.keys(settings?.source_boards ?? {}).map((key) => [key, []])),
          dedup_threshold: DEFAULT_THRESHOLD,
          followed_companies: [],
          followed_keywords: [],
          blocked_companies: [],
          auto_pipeline: false,
        }),
      });
      if (!response.ok) {
        setResetStatus({ kind: "error", status: response.status });
        return;
      }
      const next = parseSettings(body);
      if (!next) {
        setResetStatus({ kind: "error", status: 502 });
        return;
      }
      setSettings(next);
      setConfirmedSources(next.sources);
      setBoardEditor(boardEditorFor(next, sources));
      setPreferencesForm(toPreferencesForm(next));
      setAutomationForm(next.auto_pipeline);
      setScoreLimitForm(String(next.score_limit));
      setScoreLimitInvalid(false);
      setSourcesStatus({ kind: "idle" });
      setPreferencesStatus({ kind: "saved" });
      setAutomationStatus({ kind: "idle" });
      setResetStatus({ kind: "idle" });
      setResetOpen(false);
    } catch {
      setResetStatus({ kind: "error", status: 0 });
    }
  };

  const retryLoad = () => {
    setLoading(true);
    setLoadError(false);
    setOnboardingFailed(false);
    setOnboarding(null);
    setReloadToken((value) => value + 1);
  };

  const onboardingHref = localePath(locale, "/onboarding");
  const jobsHref = localePath(locale, "/jobs");

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, "/settings")}
    >
      <div className="hx-settings grid w-full max-w-5xl gap-6">
        <header className="grid gap-2">
          <h1 className="text-2xl font-semibold tracking-tight">{t(locale, "settings.title")}</h1>
          <p className="max-w-prose text-sm text-muted-foreground">{t(locale, "settings.lede")}</p>
        </header>

        {loading ? (
          <div className="grid gap-3" role="status" aria-busy="true" aria-live="polite">
            <span className="sr-only">{t(locale, "settings.loading")}</span>
            <Skeleton className="h-10 w-full max-w-xl" />
            <Skeleton className="h-48 w-full" />
          </div>
        ) : null}

        {!loading && loadError ? (
          <Card role="alert" data-testid="settings-error">
            <CardHeader>
              <CardTitle>{t(locale, "settings.loadErrorTitle")}</CardTitle>
              <CardDescription>{t(locale, "settings.loadErrorBody")}</CardDescription>
            </CardHeader>
            <CardFooter>
              <Button onClick={retryLoad} className="min-h-11">
                <RefreshCw aria-hidden />
                {t(locale, "settings.retry")}
              </Button>
            </CardFooter>
          </Card>
        ) : null}

        {!loading && !loadError ? (
          <div className="grid gap-6">
            <div className="relative">
              <Label htmlFor="settings-search" className="sr-only">
                {tc(locale, "settings.searchLabel")}
              </Label>
              <Search
                aria-hidden
                className="pointer-events-none absolute top-1/2 start-3 size-4 -translate-y-1/2 text-muted-foreground"
              />
              <Input
                id="settings-search"
                aria-controls={trimmedQuery ? "settings-results" : undefined}
                onKeyDown={(event) => {
                  if (event.nativeEvent.isComposing) return;
                  if (event.key === "Escape" && query) {
                    event.preventDefault();
                    setQuery("");
                  } else if (trimmedQuery && searchResults.length) {
                    if (event.key === "ArrowDown") {
                      event.preventDefault();
                      document.querySelector<HTMLButtonElement>("#settings-results button")?.focus();
                    } else if (event.key === "Enter" && searchResults.length === 1) {
                      event.preventDefault();
                      chooseResult(searchResults[0]);
                    }
                  }
                }}
                type="search"
                className="h-11 ps-9 pe-10 sm:h-9"
                placeholder={tc(locale, "settings.searchPlaceholder")}
                value={query}
                onChange={(event) => {
                  setQuery(event.target.value);
                  if (hit) {
                    setHit(null);
                  }
                }}
                autoComplete="off"
              />
              {query ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  className="absolute top-1/2 end-1 -translate-y-1/2"
                  onClick={() => {
                    setQuery("");
                    document.getElementById("settings-search")?.focus();
                  }}
                  aria-label={tc(locale, "settings.searchClear")}
                >
                  <X aria-hidden />
                </Button>
              ) : null}
            </div>

            {trimmedQuery ? (
              <Card
                id="settings-results"
                data-testid="settings-search-results"
                onKeyDown={(event) => {
                  if (!["ArrowUp", "ArrowDown", "Escape"].includes(event.key)) return;
                  event.preventDefault();
                  const input = document.getElementById("settings-search");
                  if (event.key === "Escape") {
                    setQuery("");
                    input?.focus();
                    return;
                  }
                  const results = Array.from(event.currentTarget.querySelectorAll("button"));
                  const index = results.indexOf(event.target as HTMLButtonElement);
                  if (event.key === "ArrowUp") (results[index - 1] ?? input)?.focus();
                  else results[index + 1]?.focus();
                }}
                role="region"
                aria-label={tc(locale, "settings.searchResults")}
              >
                <CardHeader>
                  <CardTitle>{tc(locale, "settings.searchResults")}</CardTitle>
                </CardHeader>
                <CardContent>
                  {searchResults.length === 0 ? (
                    <p className="text-sm text-muted-foreground">
                      {tc(locale, "settings.searchEmpty", { query: query.trim() })}
                    </p>
                  ) : (
                    <ul className="grid list-none gap-1 p-0">
                      {searchResults.map((entry) => (
                        <li key={entry.id}>
                          <Button variant="ghost"
                            type="button"
                            onClick={() => chooseResult(entry)}
                            className="flex h-auto min-h-11 w-full flex-wrap whitespace-normal items-center justify-between gap-2 rounded-md px-2 text-start text-sm hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring"
                          >
                            <span>{entry.label}</span>
                            <span className="text-xs text-muted-foreground">
                              {tabLabel(entry.tab)}
                            </span>
                          </Button>
                        </li>
                      ))}
                    </ul>
                  )}
                </CardContent>
              </Card>
            ) : (
              <Tabs
                dir={locale === "he" ? "rtl" : "ltr"}
                value={tab}
                onValueChange={(value) => {
                  const next = value as TabId;
                  setHit(null);
                  setTab(next);
                  replaceUrl(next);
                }}
              >
                <TabsList variant="line" aria-label={t(locale, "settings.title")} className="h-auto w-full flex-wrap justify-start gap-1">
                  <TabsTrigger className="min-h-11 px-3 sm:min-h-8" value="ai">
                    <Cpu aria-hidden />
                    {t(locale, "settings.tabAi")}
                  </TabsTrigger>
                  <TabsTrigger className="min-h-11 px-3 sm:min-h-8" value="sources">
                    <Layers aria-hidden />
                    {t(locale, "settings.tabSources")}
                  </TabsTrigger>
                  <TabsTrigger className="min-h-11 px-3 sm:min-h-8" value="preferences">
                    <SlidersHorizontal aria-hidden />
                    {t(locale, "settings.tabPreferences")}
                  </TabsTrigger>
                  <TabsTrigger className="min-h-11 px-3 sm:min-h-8" value="automation">
                    <Workflow aria-hidden />
                    {tc(locale, "settings.tabAutomation")}
                  </TabsTrigger>
                  <TabsTrigger className="min-h-11 px-3 sm:min-h-8" value="profile">
                    <UserRound aria-hidden />
                    {t(locale, "settings.tabProfile")}
                  </TabsTrigger>
                </TabsList>

            <TabsContent value="ai" className="pt-4">
              <Card>
                <CardHeader>
                  <CardTitle>{t(locale, "settings.aiTitle")}</CardTitle>
                  <CardDescription>{aiForm?.provider === "local" || aiForm?.provider === "apple_local" ? localAiCopy(locale, "localDescription") : t(locale, "settings.aiDescription")}</CardDescription>
                </CardHeader>
                <CardContent className="grid gap-4">
                  {aiForm?.provider === "own_key" || aiForm?.provider === "none" ? (
                  <div className="grid gap-3 rounded-lg border bg-muted/30 p-4" data-testid="openrouter-start">
                    <div className="grid gap-1">
                      <h3 className="text-sm font-semibold">
                        {tp(locale, "onboardingPath.title")}
                      </h3>
                      <p className="text-xs text-muted-foreground">
                        {tp(locale, "onboardingPath.lede")}
                      </p>
                    </div>
                    <div className="grid gap-2">
                      <Label htmlFor="settings-openrouter-key">
                        {tp(locale, "onboardingPath.keyLabel")}
                      </Label>
                      <div className="flex flex-col gap-2 sm:flex-row">
                        <Input
                          id="settings-openrouter-key"
                          className="h-11 flex-1 sm:h-8"
                          type="password"
                          value={startKey}
                          onChange={(event) => {
                            setStartKey(event.target.value);
                            setStartStatus({ kind: "idle" });
                          }}
                          placeholder={tp(locale, "onboardingPath.keyPlaceholder")}
                          autoComplete="new-password"
                          aria-describedby="settings-openrouter-key-hint"
                        />
                        <Button
                          type="button"
                          variant="outline"
                          className="min-h-11 shrink-0 sm:min-h-8"
                          onClick={() => void checkStartKey()}
                          disabled={startStatus.kind === "checking"}
                        >
                          {startStatus.kind === "checking"
                            ? tp(locale, "onboardingPath.checking")
                            : tp(locale, "onboardingPath.check")}
                        </Button>
                      </div>
                      <p
                        id="settings-openrouter-key-hint"
                        className="text-xs text-muted-foreground"
                      >
                        {tp(locale, "onboardingPath.keyHint")}{" "}
                        <a
                          className="underline underline-offset-2"
                          href={OPENROUTER_KEYS_PAGE}
                          target="_blank"
                          rel="noreferrer"
                        >
                          {tp(locale, "onboardingPath.getKey")}
                        </a>
                      </p>
                    </div>
                    {startStatus.kind === "invalid" ? (
                      <p className="text-sm text-destructive" role="alert">
                        {tp(locale, "onboardingPath.invalidKey")}
                      </p>
                    ) : null}
                    {startStatus.kind === "error" ? (
                      <p className="flex items-center gap-1.5 text-sm text-destructive" role="alert">
                        <CircleAlert className="size-4" aria-hidden />
                        {tp(locale, "onboardingPath.saveFailed")}
                      </p>
                    ) : null}
                    {startStatus.kind === "ready" ? (
                      <div className="grid gap-2 text-sm" role="status">
                        <p className="flex items-center gap-1.5 font-medium">
                          <CircleCheck className="size-4" aria-hidden />
                          {tp(locale, "onboardingPath.checked")}
                        </p>
                        {!startStatus.catalog || !recommendation ? (
                          <p className="text-xs text-muted-foreground">
                            {tp(locale, "onboardingPath.catalogUnavailable")}
                          </p>
                        ) : null}
                        {recommendation?.key.status === "unauthorized" ? (
                          <p className="text-sm text-destructive" role="alert">
                            {tp(locale, "onboardingPath.keyUnauthorized")}
                          </p>
                        ) : null}
                        {recommendation?.key.status === "unreachable" ? (
                          <p className="text-sm text-muted-foreground">
                            {tp(locale, "onboardingPath.keyUnreachable")}
                          </p>
                        ) : null}
                        {recommendation?.key.status === "ok" ? (
                          <>
                            <p>
                              {tp(locale, "onboardingPath.budget", {
                                requests: formatNumber(locale, recommendation.key.requests_today),
                                rate: formatNumber(locale, recommendation.key.requests_per_minute),
                              })}
                            </p>
                            <p className="text-xs text-muted-foreground">
                              {recommendation.key.limit_usd !== null &&
                              recommendation.key.limit_remaining_usd !== null
                                ? tp(locale, "onboardingPath.limit", {
                                    remaining: formatNumber(
                                      locale,
                                      recommendation.key.limit_remaining_usd,
                                      { minimumFractionDigits: 2, maximumFractionDigits: 4 },
                                    ),
                                    limit: formatNumber(locale, recommendation.key.limit_usd, {
                                      minimumFractionDigits: 2,
                                      maximumFractionDigits: 4,
                                    }),
                                  })
                                : recommendation.key.limit_usd === null &&
                                    recommendation.key.limit_remaining_usd === null
                                  ? tp(locale, "onboardingPath.noLimit")
                                  : tp(locale, "onboardingPath.limitUnknown")}
                            </p>
                            {recommendation.key.requests_today <= 50 ? (
                              <p className="text-xs text-muted-foreground">
                                {tp(locale, "onboardingPath.budgetPurchaseHint")}
                              </p>
                            ) : null}
                          </>
                        ) : null}
                        {recommendation && recommendation.models.length > 0 ? (
                          <div className="grid gap-1">
                            <p className="text-xs font-medium">
                              {tp(locale, "onboardingPath.modelsTitle")}
                            </p>
                            <ul className="grid gap-1">
                              {recommendation.models.map((model) => (
                                <li
                                  key={model.id}
                                  className="flex flex-wrap items-baseline justify-between gap-x-3 text-xs text-muted-foreground"
                                >
                                  <span className="font-mono">{model.id}</span>
                                  <span>
                                    {tp(locale, "onboardingPath.context", {
                                      count: formatNumber(locale, model.context_length),
                                    })}
                                    {model.id === recommendation.recommended_model ? (
                                      <span className="ml-2 font-medium text-foreground">
                                        {tp(locale, "onboardingPath.recommended")}
                                      </span>
                                    ) : null}
                                  </span>
                                </li>
                              ))}
                            </ul>
                          </div>
                        ) : null}
                        <p className="text-xs text-muted-foreground">
                          {tp(locale, "onboardingPath.applied")}
                        </p>
                      </div>
                    ) : null}
                  </div>
                  ) : null}
                  <div className="grid gap-2">
                    <Label htmlFor="settings-provider">{t(locale, "settings.provider")}</Label>
                    <Select
                      value={aiForm?.provider ?? "none"}
                      onValueChange={(value) => {
                        if (!aiForm || !isProvider(value)) {
                          return;
                        }
                        setHit(null);
                        changeProvider(value);
                      }}
                    >
                      <SelectTrigger id="settings-provider" className="h-11 w-full sm:h-8">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="none">{t(locale, "settings.providerNone")}</SelectItem>
                        <SelectItem value="own_key">{t(locale, "settings.providerOwnKey")}</SelectItem>
                        <SelectItem value="local">{t(locale, "settings.providerLocal")}</SelectItem>
                        <SelectItem value="openai_compatible">{t(locale, "settings.providerOpenAiCompatible")}</SelectItem>
                        <SelectItem value="anthropic_compatible">{t(locale, "settings.providerAnthropicCompatible")}</SelectItem>
                        <SelectItem value="huggingface">Hugging Face</SelectItem>
                        <SelectItem value="cloudflare_workers_ai">Cloudflare Workers AI</SelectItem>
                        <SelectItem value="apple_local">{t(locale, "settings.providerAppleLocal")}</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>

                  {hit && hit !== "settings-provider" && searchIndex.some((entry) => entry.id === hit && entry.tab === "ai")
                    && aiForm && (
                      (hit === "settings-custom-url" && !(CUSTOM_PROVIDERS as readonly string[]).includes(aiForm.provider))
                      || (hit.startsWith("settings-local-") && aiForm.provider !== "local")
                      || (["settings-model", "settings-api-key", "settings-reasoning"].includes(hit)
                        && !REMOTE_PROVIDERS.includes(aiForm.provider) && !(hit === "settings-model" && aiForm.provider === "local"))
                    ) ? (
                    <p role="status" className="text-sm text-muted-foreground">{tc(locale, "settings.searchProviderHint")}</p>
                  ) : null}
                  {aiForm?.provider === "local" ? (
                    <div className="grid gap-2">
                      <Label htmlFor="settings-local-url">{t(locale, "settings.localBaseUrl")}</Label>
                      <Input
                        id="settings-local-url"
                        className="h-11 sm:h-8"
                        value={aiForm.localBaseUrl}
                        onChange={(event) => {
                          const value = event.target.value;
                          setAiForm({ ...aiForm, localBaseUrl: value });
                          setAiStatus({ kind: "idle" });
                        }}
                        placeholder="http://localhost:11434"
                        autoComplete="off"
                      />
                    </div>
                  ) : null}

                  {aiForm && (CUSTOM_PROVIDERS as readonly string[]).includes(aiForm.provider) ? (
                    <div className="grid gap-2">
                      <Label htmlFor="settings-custom-url">{t(locale, "settings.customBaseUrl")}</Label>
                      <Input
                        id="settings-custom-url"
                        className="h-11 sm:h-8"
                        value={aiForm.customBaseUrl}
                        onChange={(event) => {
                          const value = event.target.value;
                          setAiForm({ ...aiForm, customBaseUrl: value, apiKey: "" });
                          setAiStatus({ kind: "idle" });
                        }}
                        placeholder="https://api.example.com/v1"
                        autoComplete="off"
                        aria-describedby="settings-custom-url-hint"
                      />
                      <p id="settings-custom-url-hint" className="text-xs text-muted-foreground">
                        {t(locale, "settings.customBaseUrlHint")}
                      </p>
                    </div>
                  ) : null}

                  {aiForm?.provider === "cloudflare_workers_ai" ? (
                    <div className="grid gap-2">
                      <Label htmlFor="settings-cloudflare-account">{tc(locale, "settings.cloudflareAccount")}</Label>
                      <Input id="settings-cloudflare-account" value={aiForm.cloudflareAccountId} autoComplete="off" maxLength={32}
                        onChange={(event) => { setAiForm({ ...aiForm, cloudflareAccountId: event.target.value, apiKey: "" }); setAiStatus({ kind: "idle" }); }} />
                      <p className="text-xs text-muted-foreground">{tc(locale, "settings.cloudflareAccountHint")}</p>
                    </div>
                  ) : null}
                  {aiForm?.provider === "huggingface" ? <p className="text-xs text-muted-foreground">{tc(locale, "settings.huggingfaceHint")}</p> : null}
                  {aiForm?.provider === "local" ? (
                    <OllamaModelFields
                      locale={locale}
                      baseUrl={aiForm.localBaseUrl}
                      model={aiForm.model}
                      disabled={aiStatus.kind === "saving"}
                      onModelChange={(model) => {
                        setAiForm({ ...aiForm, model });
                        setAiStatus({ kind: "idle" });
                        setTestStatus({ kind: "idle" });
                      }}
                    />
                  ) : null}
                  {aiForm?.provider === "apple_local" ? <AppleModelStatus locale={locale} /> : null}

                  {aiForm && REMOTE_PROVIDERS.includes(aiForm.provider) ? (
                  <>
                  <div className="grid gap-2">
                    <Label htmlFor="settings-model">{t(locale, "settings.model")}</Label>
                    <Input
                      id="settings-model"
                      className="h-11 sm:h-8"
                      value={aiForm?.model ?? ""}
                      onChange={(event) => {
                        if (!aiForm) {
                          return;
                        }
                        setAiForm({ ...aiForm, model: event.target.value });
                        setAiStatus({ kind: "idle" });
                      }}
                      placeholder={aiForm?.provider === "huggingface" ? "org/model:provider" : aiForm?.provider === "cloudflare_workers_ai" ? "@cf/provider/model" : aiForm?.provider === "own_key" ? DEFAULT_OWN_KEY_MODEL : ""}
                      autoComplete="off"
                    />
                    <p className="text-xs text-muted-foreground">
                      {aiForm?.provider === "own_key" ? t(locale, "settings.modelHint") : tc(locale, "settings.exactProviderModelHint")}
                    </p>
                    <p className="text-xs text-muted-foreground">
                      {t(locale, "settings.advancedModelIdHint")}
                    </p>
                  </div>

                  <div className="grid gap-2">
                    <Label htmlFor="settings-reasoning">{t(locale, "settings.reasoning")}</Label>
                    <Select
                      value={aiForm?.reasoning ?? "off"}
                      disabled={aiForm?.provider !== "own_key"}
                      onValueChange={(value) => {
                        if (!aiForm || !isReasoning(value)) {
                          return;
                        }
                        setAiForm({ ...aiForm, reasoning: value });
                        setAiStatus({ kind: "idle" });
                      }}
                    >
                      <SelectTrigger id="settings-reasoning" className="h-11 w-full sm:h-8">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="off">{t(locale, "settings.reasoningOff")}</SelectItem>
                        <SelectItem value="low">{t(locale, "settings.reasoningLow")}</SelectItem>
                        <SelectItem value="medium">{t(locale, "settings.reasoningMedium")}</SelectItem>
                        <SelectItem value="high">{t(locale, "settings.reasoningHigh")}</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>

                  </>
                  ) : null}

                  {aiForm && REMOTE_PROVIDERS.includes(aiForm.provider) ? (
                    <div className="grid gap-2">
                      <Label htmlFor="settings-api-key">{t(locale, "settings.apiKey")}</Label>
                      <Input
                        id="settings-api-key"
                        className="h-11 sm:h-8"
                        type="password"
                        value={aiForm?.apiKey ?? ""}
                        onChange={(event) => {
                          if (!aiForm) {
                            return;
                          }
                          setAiForm({ ...aiForm, apiKey: event.target.value });
                          setAiStatus({ kind: "idle" });
                        }}
                        placeholder={
                          llm?.api_key_configured && llm.provider === aiForm.provider && (llm.custom_base_url ?? "") === aiForm.customBaseUrl.trim() && (llm.cloudflare_account_id ?? "") === aiForm.cloudflareAccountId.trim()
                            ? t(locale, "settings.apiKeyConfigured")
                            : t(locale, "settings.apiKeyMissing")
                        }
                        autoComplete="new-password"
                        aria-describedby="settings-api-key-hint"
                      />
                      <p id="settings-api-key-hint" className="text-xs text-muted-foreground">
                        {t(locale, "settings.apiKeyHint")}
                      </p>
                    </div>
                  ) : null}
                </CardContent>
                <CardFooter className="flex-wrap gap-2">
                  <Button
                    aria-busy={aiStatus.kind === "saving"}
                    onClick={saveAi}
                    disabled={!aiDirty || aiStatus.kind === "saving"}
                    className="min-h-11 sm:min-h-8"
                  >
                    <Save aria-hidden /> {t(locale, "settings.save")}
                  </Button>
                  <Button
                    variant="outline"
                    onClick={() => {
                      if (llm) {
                        providerDrafts.current = {};
                        setAiForm(toAiForm(llm));
                      }
                      setStartKey("");
                      setStartStatus({ kind: "idle" });
                      setAiStatus({ kind: "idle" });
                      setTestStatus({ kind: "idle" });
                    }}
                    disabled={!aiDirty || aiStatus.kind === "saving"}
                    className="min-h-11 sm:min-h-8"
                  >
                    <Undo2 aria-hidden /> {t(locale, "settings.revert")}
                  </Button>
                  <Separator orientation="vertical" className="hidden h-6 sm:block" />
                  <Button
                    variant="outline"
                    aria-busy={testStatus.kind === "running"}
                    onClick={testModel}
                    disabled={testStatus.kind === "running" || aiDirty || aiForm?.provider === "none"}
                    className="min-h-11 sm:min-h-8"
                  >
                    <Activity aria-hidden />
                    {testStatus.kind === "running"
                      ? t(locale, "settings.testRunning")
                      : t(locale, "settings.testModel")}
                  </Button>
                  <div className="basis-full">
                    {aiDirty ? <p className="mb-2 text-xs text-muted-foreground">{localAiCopy(locale, "saveBeforeTest")}</p> : null}
                    <StatusLine locale={locale} status={aiStatus} />
                    {testStatus.kind === "ok" ? (
                      <p className="flex items-center gap-1.5 text-sm" role="status">
                        <CircleCheck className="size-4" aria-hidden />
                        {t(locale, "settings.testOk", {
                          latency: formatNumber(locale, Math.round(testStatus.latencyMs)),
                        })}
                      </p>
                    ) : null}
                    {testStatus.kind === "error" ? (
                      <p className="flex items-center gap-1.5 text-sm text-destructive" role="alert">
                        <CircleAlert className="size-4" aria-hidden />
                        {testStatus.detail ??
                          (testStatus.status === 422
                            ? t(locale, "settings.testNotConfigured")
                            : testStatus.status === 503
                              ? t(locale, "settings.testUnreachable")
                              : t(locale, "settings.testFailed"))}
                      </p>
                    ) : null}
                  </div>
                </CardFooter>
              </Card>
            </TabsContent>

            <TabsContent value="sources" className="pt-4">
              <SettingsLocalRegistry locale={locale} draft={{
                boards: registryDraftBoards,
                accepts: registryAccepts,
                disabled: sourceWritePending,
                hasStagedBoards: Object.values(boardEditor.stagedBoards).some((boards) => boards.length > 0),
                stage: stageRegistryBoards,
              }} signedPack={<CompanyPack locale={locale} disabled={sourcesDirty || sourceWritePending}
                reload={reloadSourceSettings} />} />
              <Card>
                <CardHeader>
                  <CardTitle ref={sourcesTitle} tabIndex={-1} role="heading" aria-level={2}>
                    {t(locale, "settings.sourcesTitle")}
                  </CardTitle>
                  <CardDescription>{t(locale, "settings.sourcesDescription")}</CardDescription>
                </CardHeader>
                <CardContent>
                  {sources && sources.length > 0 ? (
                    <ul className="grid list-none gap-3 p-0">
                      {sources.map((source) => (
                        <li key={source.id} className="settings-source">
                          <label className="flex min-h-11 cursor-pointer flex-wrap items-center justify-between gap-3 p-3">
                            <span className="flex min-w-0 flex-col gap-1">
                              <span className="flex flex-wrap items-center gap-2">
                                <span className="text-sm font-medium">{source.label}</span>
                                {source.available ? null : (
                                  <Badge variant="outline">
                                    {t(locale, "settings.sourceUnavailable")}
                                  </Badge>
                                )}
                              </span>
                              {source.description ? (
                                <span className="text-xs text-muted-foreground">
                                  {source.description}
                                </span>
                              ) : null}
                              {source.restingUntil ? (
                                <span className="text-xs text-destructive" data-testid={`source-resting-${source.id}`}>
                                  {t(locale, "settings.sourceResting")}{" "}
                                  <bdi>{new Date(source.restingUntil).toLocaleString(locale)}</bdi>
                                </span>
                              ) : null}
                              {source.available || !source.reason ? null : (
                                <span
                                  className="text-xs text-destructive"
                                  data-testid={`source-reason-${source.id}`}
                                >
                                  {source.reason}
                                </span>
                              )}
                            </span>
                            <span className="flex items-center gap-2">
                              <Checkbox
                                id={`source-${source.id}`}
                                className="size-5"
                                checked={Boolean(sourceForm[source.id])}
                                disabled={savingBoards || (!source.available && !sourceForm[source.id])}
                                onCheckedChange={(checked) => autosaveSourceToggle(source.id, checked === true)}
                              />
                              <span className="text-sm text-muted-foreground">
                                {sourceForm[source.id]
                                  ? t(locale, "settings.sourceOn")
                                  : t(locale, "settings.sourceOff")}
                              </span>
                            </span>
                          </label>
                          {source.boardKind !== "none" && (sourceForm[source.id] || (
                            JSON.stringify(registryDraftBoards[source.id] ?? []) !==
                              JSON.stringify(boardEditor.baseline[source.id] ?? [])
                          )) ? (
                            <div className="border-t border-border p-3">
                              <Label htmlFor={`boards-${source.id}`}>
                                {boardLabel(locale, source)}
                              </Label>
                              {source.boardKind === "feed" ? (
                                <Textarea
                                  id={`boards-${source.id}`}
                                  dir="ltr"
                                  className="mt-1"
                                  value={boardForm[source.id] ?? ""}
                                  placeholder={tc(locale, "settings.feedPlaceholder")}
                                  onChange={(event) => {
                                    const value = event.target.value;
                                    setBoardEditor((editor) => ({
                                      ...editor, drafts: { ...editor.drafts, [source.id]: value },
                                    }));
                                    setSourcesStatus({ kind: "idle" });
                                  }}
                                />
                              ) : (
                                <Input
                                  id={`boards-${source.id}`}
                                  dir="ltr"
                                  className="mt-1"
                                  value={boardForm[source.id] ?? ""}
                                  placeholder={t(locale, "settings.boardsPlaceholder")}
                                  onChange={(event) => {
                                    const value = event.target.value;
                                    const tokens = boardTokens(value, source);
                                    setBoardEditor((editor) => ({
                                      ...editor,
                                      drafts: { ...editor.drafts, [source.id]: value },
                                      stagedBoards: {
                                        ...editor.stagedBoards,
                                        [source.id]: (editor.stagedBoards[source.id] ?? [])
                                          .filter((token) => tokens.includes(token)),
                                      },
                                    }));
                                    setSourcesStatus({ kind: "idle" });
                                  }}
                                />
                              )}
                              <p className="mt-1 text-xs text-muted-foreground">
                                {source.boardKind === "feed" ? tc(locale, "settings.feedBoardsHint") : t(locale, "settings.boardsHint")}
                              </p>
                              {boardIssueFor(source.id) ? (
                                <p
                                  className="mt-1 text-xs text-destructive"
                                  role="alert"
                                  data-testid={`boards-error-${source.id}`}
                                >
                                  {boardIssueMessage(locale, boardIssueFor(source.id)!, source)}
                                </p>
                              ) : null}
                            </div>
                          ) : source.boardKind !== "none" && boardEditor.baseline[source.id]?.length ? (
                            <div className="border-t border-border p-3">
                              <p id={`saved-boards-${source.id}-label`} className="text-sm font-medium">
                                {source.boardKind === "feed" ? tc(locale, "settings.savedFeeds") : t(locale, "settings.savedBoards")}
                              </p>
                              <ul aria-labelledby={`saved-boards-${source.id}-label`} className="mt-1 space-y-1 text-sm">
                                {boardEditor.baseline[source.id].map((board) => (
                                  <li key={board} className="flex items-center justify-between gap-2">
                                    <bdi dir="ltr" className="break-all font-mono">{board}</bdi>
                                    <Button type="button" variant="outline" className="min-h-11"
                                      aria-label={tc(locale, "settings.removeBoard") + " " + board}
                                      disabled={sourceWritePending}
                                      onClick={() => {
                                        const id = source.id;
                                        focusBoard.current = id;
                                        setBoardEditor((editor) => {
                                          const remaining = editor.baseline[id].filter((token) => token !== board);
                                          const value = remaining.join(source.boardKind === "feed" ? "\n" : ", ");
                                          return { ...editor, drafts: { ...editor.drafts, [id]: value } };
                                        });
                                        setSourcesStatus({ kind: "idle" });
                                      }}>
                                      {tc(locale, "settings.removeBoard")}
                                    </Button>
                                  </li>
                                ))}
                              </ul>
                              <p className="mt-1 text-xs text-muted-foreground">
                                {t(locale, "settings.savedBoardsOffHint")}
                              </p>
                            </div>
                          ) : null}
                          {source.id === "airtable" ? (
                            <div className="border-t border-border p-3">
                              <Label htmlFor="airtable-csv">
                                {tc(locale, "settings.airtablePaste")}
                              </Label>
                              <Textarea
                                id="airtable-csv"
                                className="mt-1 min-h-24 font-mono text-xs"
                                value={airtableCsv}
                                placeholder="5/12/2026,Engineering,Platform Engineer,Example Robotics,Tools,https://robotics.example/jobs/platform/"
                                onChange={(event) => {
                                  setAirtableCsv(event.target.value);
                                  setAirtableStatus({ kind: "idle" });
                                }}
                              />
                              <div className="mt-2 flex flex-wrap items-center gap-2">
                                <Button
                                  variant="outline"
                                  aria-busy={airtableStatus.kind === "running"}
                                  onClick={importAirtableCsv}
                                  disabled={
                                    !airtableCsv.trim() || airtableStatus.kind === "running"
                                  }
                                  className="min-h-11 sm:min-h-8"
                                >
                                  <FileUp aria-hidden /> {tc(locale, "settings.airtableImport")}
                                </Button>
                                {airtableStatus.kind === "done" ? (
                                  <p
                                    className="text-sm text-muted-foreground"
                                    data-testid="airtable-csv-result"
                                  >
                                    {`${t(locale, "settings.fetchAccepted")}: ${formatNumber(locale, airtableStatus.accepted)} · `}
                                    {`${t(locale, "settings.fetchDuplicates")}: ${formatNumber(locale, airtableStatus.duplicates)} · `}
                                    {`${t(locale, "settings.fetchFailures")}: ${formatNumber(locale, airtableStatus.failures)}`}
                                  </p>
                                ) : null}
                                {airtableStatus.kind === "error" ? (
                                  <p
                                    className="text-sm text-destructive"
                                    data-testid="airtable-csv-error"
                                  >
                                    {t(locale, "settings.fetchFailed")}
                                  </p>
                                ) : null}
                              </div>
                            </div>
                          ) : null}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="text-sm text-muted-foreground" data-testid="sources-empty">
                      {t(locale, "settings.sourcesEmpty")}
                    </p>
                  )}
                </CardContent>
                <CardFooter className="flex-wrap gap-2">
                  {sourcesDirty ? (
                    <>
                      <Button
                        aria-busy={sourceWritePending}
                        onClick={saveSources}
                        disabled={sourceWritePending || boardsInvalid}
                        className="min-h-11 sm:min-h-8"
                      >
                        <Save aria-hidden /> {t(locale, "settings.save")}
                      </Button>
                      <Button
                        variant="outline"
                        onClick={() => {
                          sourcesTitle.current?.focus();
                          if (settings) {
                            setBoardEditor(boardEditorFor(settings, sources));
                          }
                          setSourcesStatus({ kind: "idle" });
                        }}
                        disabled={sourceWritePending}
                        className="min-h-11 sm:min-h-8"
                      >
                        <Undo2 aria-hidden /> {t(locale, "settings.revert")}
                      </Button>
                    </>
                  ) : null}
                  <Button
                    variant="outline"
                    aria-busy={ingestStatus.kind === "running"}
                    onClick={runIngest}
                    aria-describedby={fetchHint ? "fetch-source-hint" : undefined}
                    disabled={fetchDisabled}
                    className="min-h-11 sm:min-h-8"
                  >
                    <RefreshCw aria-hidden />
                    {ingestStatus.kind === "running"
                      ? t(locale, "settings.fetching")
                      : t(locale, "settings.fetchNow")}
                  </Button>
                  <div className="basis-full">
                    {fetchHint && <p role="status" id="fetch-source-hint" className="text-sm text-muted-foreground">{fetchHint}</p>}
                    {(!fetchHint || sourcesStatus.kind === "error") && <StatusLine locale={locale} status={sourcesStatus} />}
                    {ingestStatus.kind === "done" ? (
                      <p className="text-sm text-muted-foreground" data-testid="ingest-result">
                        {`${t(locale, "settings.fetchAccepted")}: ${formatNumber(locale, ingestStatus.accepted)} · `}
                        {`${t(locale, "settings.fetchDuplicates")}: ${formatNumber(locale, ingestStatus.duplicates)} · `}
                        {`${t(locale, "settings.fetchFailures")}: ${formatNumber(locale, ingestStatus.failures)}`}
                      </p>
                    ) : null}
                    {ingestStatus.kind === "error" ? (
                      <p className="text-sm text-destructive" data-testid="ingest-error">
                        {t(locale, "settings.fetchFailed")}
                      </p>
                    ) : null}
                  </div>
                </CardFooter>
              </Card>
              <PackSubscriptionPanel locale={locale} onImportsChanged={() => {
                void reloadSourceSettings().catch(() => { /* A later Settings reload reads the latest boards. */ });
              }} />
            </TabsContent>

            <TabsContent value="preferences" className="pt-4">
              <section id="settings-experience" className="grid gap-3">
                <ExperienceSwitch value={experience.mode} onChange={(mode) => void experience.setExperienceMode(mode)} locale={locale} disabled={experience.status === "loading"} />
                {experience.isLoading ? (
                  <p role="status" className="text-sm text-muted-foreground">
                    {experienceCopy(locale, "experience.sync.loading")}
                  </p>
                ) : null}
                {experience.isError ? (
                  <p role="alert" className="text-sm text-destructive">
                    {experienceCopy(locale, "experience.sync.error")}
                  </p>
                ) : null}
              </section>
              <Card>
                <CardHeader>
                  <CardTitle>{t(locale, "settings.preferencesTitle")}</CardTitle>
                  <CardDescription>{t(locale, "settings.preferencesDescription")}</CardDescription>
                </CardHeader>
                <CardContent className="grid gap-4">
                  <div className="grid gap-2">
                    <Label htmlFor="settings-followed-companies">
                      {t(locale, "settings.followedCompanies")}
                    </Label>
                    <Input
                      id="settings-followed-companies"
                      className="h-11 sm:h-8"
                      value={preferencesForm?.followedCompanies ?? ""}
                      onBlur={autosavePreferences}
                      onChange={(event) => {
                        if (!preferencesForm) {
                          return;
                        }
                        setPreferencesForm({ ...preferencesForm, followedCompanies: event.target.value });
                        setPreferencesStatus({ kind: "idle" });
                      }}
                      aria-describedby="settings-followed-companies-hint"
                    />
                    <p id="settings-followed-companies-hint" className="text-xs text-muted-foreground">
                      {t(locale, "settings.followedCompaniesHint", { max: MAX_FOLLOWED_COMPANIES })}
                    </p>
                  </div>
                  <div className="grid gap-2">
                    <Label htmlFor="settings-followed-keywords">
                      {t(locale, "settings.followedKeywords")}
                    </Label>
                    <Input
                      id="settings-followed-keywords"
                      className="h-11 sm:h-8"
                      value={preferencesForm?.followedKeywords ?? ""}
                      onBlur={autosavePreferences}
                      onChange={(event) => {
                        if (!preferencesForm) {
                          return;
                        }
                        setPreferencesForm({ ...preferencesForm, followedKeywords: event.target.value });
                        setPreferencesStatus({ kind: "idle" });
                      }}
                      aria-describedby="settings-followed-keywords-hint"
                    />
                    <p id="settings-followed-keywords-hint" className="text-xs text-muted-foreground">
                      {t(locale, "settings.followedKeywordsHint", { max: MAX_FOLLOWED_KEYWORDS })}
                    </p>
                  </div>
                  <div className="grid gap-2">
                    <Label htmlFor="settings-blocked-companies">
                      {t(locale, "settings.blockedCompanies")}
                    </Label>
                    <Input
                      id="settings-blocked-companies"
                      className="h-11 sm:h-8"
                      value={preferencesForm?.blockedCompanies ?? ""}
                      onBlur={autosavePreferences}
                      onChange={(event) => {
                        if (!preferencesForm) {
                          return;
                        }
                        setPreferencesForm({ ...preferencesForm, blockedCompanies: event.target.value });
                        setPreferencesStatus({ kind: "idle" });
                      }}
                    />
                  </div>
                  <div className="grid gap-2">
                    <Label htmlFor="settings-threshold">{t(locale, "settings.threshold")}</Label>
                    <Input
                      id="settings-threshold"
                      className="h-11 w-32 sm:h-8"
                      inputMode="decimal"
                      value={preferencesForm?.threshold ?? ""}
                      onBlur={autosavePreferences}
                      onChange={(event) => {
                        if (!preferencesForm) {
                          return;
                        }
                        setPreferencesForm({ ...preferencesForm, threshold: event.target.value });
                        setPreferencesStatus({ kind: "idle" });
                      }}
                      aria-describedby="settings-threshold-hint"
                    />
                    <p id="settings-threshold-hint" className="text-xs text-muted-foreground">
                      {t(locale, "settings.thresholdHint")}
                    </p>
                  </div>
                </CardContent>
                <CardFooter className="flex-wrap gap-2">
                  <Separator orientation="vertical" className="hidden h-6 sm:block" />
                  <Button
                    variant="outline"
                    onClick={() => {
                      setResetStatus({ kind: "idle" });
                      setResetOpen(true);
                    }}
                    className="min-h-11 sm:min-h-8"
                  >
                    <RotateCcw aria-hidden /> {tc(locale, "settings.resetDefaults")}
                  </Button>
                  <div className="basis-full">
                    <StatusLine locale={locale} status={preferencesStatus} />
                  </div>
                </CardFooter>
              </Card>
            </TabsContent>

            <TabsContent value="automation" className="pt-4">
              <Card>
                <CardHeader>
                  <CardTitle>{tc(locale, "settings.automationTitle")}</CardTitle>
                  <CardDescription>{tc(locale, "settings.automationDescription")}</CardDescription>
                </CardHeader>
                <CardContent>
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="grid gap-1">
                      <p className="text-sm font-medium">{t(locale, "settings.autoPipeline")}</p>
                      <p id="settings-auto-pipeline-hint" className="text-xs text-muted-foreground">
                        {t(locale, "settings.autoPipelineHint")}
                      </p>
                    </div>
                    <Switch
                      id="settings-auto-pipeline"
                      aria-label={t(locale, "settings.autoPipeline")}
                      aria-describedby="settings-auto-pipeline-hint"
                      checked={automationForm ?? false}
                      disabled={automationStatus.kind === "saving"}
                      onCheckedChange={(checked) => {
                        autosaveAutomation(Boolean(checked));
                      }}
                    />
                  </div>
                  <Separator className="my-4" />
                  <div className="grid gap-2">
                    <Label htmlFor="settings-score-limit">
                      {tc(locale, "settings.scoreLimitLabel")}
                    </Label>
                    <Input
                      id="settings-score-limit"
                      className="h-11 w-32 sm:h-8"
                      type="number"
                      inputMode="numeric"
                      min={0}
                      max={MAX_SCORE_LIMIT}
                      step={1}
                      value={scoreLimitForm ?? ""}
                      onBlur={autosaveScoreLimit}
                      onChange={(event) => {
                        setScoreLimitForm(event.target.value);
                        setScoreLimitInvalid(false);
                        if (automationStatus.kind === "error") {
                          setAutomationStatus({ kind: "idle" });
                        }
                      }}
                      aria-describedby="settings-score-limit-hint settings-score-limit-note settings-score-limit-range"
                      aria-invalid={scoreLimitInvalid || undefined}
                    />
                    <p id="settings-score-limit-hint" className="text-xs text-muted-foreground">
                      {tc(locale, "settings.scoreLimitHint")}
                    </p>
                    <p id="settings-score-limit-note" className="text-xs text-muted-foreground">
                      {tc(locale, "settings.scoreLimitNote")}
                    </p>
                    <p id="settings-score-limit-range" className="text-xs text-muted-foreground">
                      {tc(locale, "settings.scoreLimitRange", { max: MAX_SCORE_LIMIT })}
                    </p>
                    {scoreLimitInvalid ? (
                      <p className="text-sm text-destructive" role="alert">
                        {tc(locale, "settings.scoreLimitInvalid", { max: MAX_SCORE_LIMIT })}
                      </p>
                    ) : null}
                  </div>
                  <Separator className="my-4" />
                  <div className="grid gap-2" data-testid="scoring-status-panel">
                    <p className="text-sm font-medium">{tc(locale, "settings.scoringStatusTitle")}</p>
                    {scoringView.kind === "loading" ? (
                      <p className="text-sm text-muted-foreground" role="status" aria-live="polite">
                        {tc(locale, "settings.scoringStatusLoading")}
                      </p>
                    ) : null}
                    {scoringView.kind === "error" ? (
                      <div className="flex flex-wrap items-center gap-2">
                        <p className="flex items-center gap-1.5 text-sm text-destructive" role="alert" data-testid="scoring-status-error">
                          <CircleAlert className="size-4" aria-hidden />
                          {tc(locale, "settings.scoringStatusError")}
                        </p>
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          onClick={reloadScoring}
                          className="min-h-8"
                        >
                          {t(locale, "settings.retry")}
                        </Button>
                      </div>
                    ) : null}
                    {scoringView.kind === "loaded" ? (
                      <div className="grid gap-2" data-testid="scoring-status">
                        <p className="text-sm" role="status">
                          {tc(locale, "settings.scoringUnscored", {
                            count: formatNumber(locale, scoringView.status.unscored_backlog),
                          })}
                        </p>
                        {Object.keys(scoringView.status.skipped_reasons).length > 0 ? (
                          <ul className="grid list-none gap-1 p-0 text-xs text-muted-foreground">
                            {Object.entries(scoringView.status.skipped_reasons).map(([reason, count]) => (
                              <li key={reason}>
                                {`${reason}: ${formatNumber(locale, count)}`}
                              </li>
                            ))}
                          </ul>
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                </CardContent>
                <CardFooter className="flex-wrap gap-2">
                  <div className="basis-full">
                    <StatusLine locale={locale} status={automationStatus} />
                  </div>
                </CardFooter>
              </Card>
            </TabsContent>

            <TabsContent value="profile" className="pt-4">
              <Card>
                <CardHeader>
                  <CardTitle>{t(locale, "settings.profileTitle")}</CardTitle>
                  <CardDescription>{t(locale, "settings.profileDescription")}</CardDescription>
                </CardHeader>
                <CardContent>
                  {onboardingFailed ? (
                    <p className="text-sm text-muted-foreground" data-testid="profile-unavailable">
                      {t(locale, "settings.profileUnavailable")}
                    </p>
                  ) : onboarding === null ? (
                    <Skeleton className="h-24 w-full" />
                  ) : (
                    <dl className="grid gap-4 sm:grid-cols-2">
                      <div>
                        <dt className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
                          {t(locale, "settings.profileName")}
                        </dt>
                        <dd>{onboarding.profile?.full_name ?? t(locale, "settings.profileMissing")}</dd>
                      </div>
                      <div>
                        <dt className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
                          {t(locale, "settings.profileHeadline")}
                        </dt>
                        <dd>{onboarding.profile?.headline ?? t(locale, "settings.profileMissing")}</dd>
                      </div>
                      <div>
                        <dt className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
                          {t(locale, "settings.profileVersion")}
                        </dt>
                        <dd>
                          {onboarding.profile_version === null
                            ? t(locale, "settings.profileMissing")
                            : formatNumber(locale, onboarding.profile_version)}
                        </dd>
                      </div>
                      <div>
                        <dt className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
                          {t(locale, "settings.profileSources")}
                        </dt>
                        <dd>
                          {formatNumber(
                            locale,
                            settings
                              ? Object.values(settings.sources).filter(Boolean).length
                              : 0,
                          )}
                        </dd>
                      </div>
                    </dl>
                  )}
                </CardContent>
                <CardFooter className="flex-wrap gap-2">
                  <Button asChild className="min-h-11 sm:min-h-8">
                    <Link href={onboardingHref}><Pencil aria-hidden /> {t(locale, "settings.profileEdit")}</Link>
                  </Button>
                  <Button asChild variant="outline" className="min-h-11 sm:min-h-8">
                    <Link href={jobsHref}><BriefcaseBusiness aria-hidden /> {t(locale, "settings.profileJobs")}</Link>
                  </Button>
                </CardFooter>
              </Card>
            </TabsContent>
              </Tabs>
            )}
          </div>
        ) : null}

        <Dialog
          open={resetOpen}
          onOpenChange={(open) => {
            if (!open && resetStatus.kind !== "saving") {
              setResetOpen(false);
              setResetStatus({ kind: "idle" });
            }
          }}
        >
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{tc(locale, "settings.resetTitle")}</DialogTitle>
              <DialogDescription>{tc(locale, "settings.resetBody")}</DialogDescription>
            </DialogHeader>
            <StatusLine locale={locale} status={resetStatus} />
            <DialogFooter>
              <Button
                variant="outline"
                onClick={() => {
                  setResetOpen(false);
                  setResetStatus({ kind: "idle" });
                }}
                disabled={resetStatus.kind === "saving"}
                className="min-h-11 sm:min-h-8"
              >
                {tc(locale, "settings.resetCancel")}
              </Button>
              <Button
                onClick={confirmReset}
                disabled={resetStatus.kind === "saving"}
                className="min-h-11 sm:min-h-8"
              >
                {tc(locale, "settings.resetConfirm")}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
        <ProjectCredit locale={locale} />
      </div>
    </AppShell>
  );
}
