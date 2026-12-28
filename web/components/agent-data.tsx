"use client";

import { useEffect, useMemo, useState } from "react";
import {
  Building2,
  CircleAlert,
  CircleCheck,
  Crosshair,
  Download,
  ExternalLink,
  FlaskConical,
  Plus,
  Radio,
  RefreshCw,
  Search,
  Trash2,
} from "lucide-react";

import laneCopy from "@/messages/lanes/agent-data.json";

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
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { runLabel } from "@/lib/agent-refinement";
import { Textarea } from "@/components/ui/textarea";
import { formatDate, formatNumber, localePath, type Locale, type MessageValues } from "@/i18n";
import { useAccount } from "@/lib/account";
import { API_BASE } from "@/lib/api-base";
import { SourceCredit, linkRel, postingLink } from "@/components/source-credit";

const PAGE_LIMIT = 20;

const COMPANY_SOURCES = ["greenhouse", "lever", "ashby"] as const;
const QUERY_INTENTS = ["seed", "expansion_probe", "recovery"] as const;
const QUERY_CHANNELS = ["web_search", "board", "hn", "funding_rss"] as const;
const PROBE_KINDS = [
  "classify_signal",
  "relevance_gate",
  "boot_decomposition",
] as const;
const SIGNAL_CHANNELS = ["hn", "funding_rss", "web_search"] as const;
const SIGNAL_RESOLUTIONS = ["resolved", "ambiguous", "unresolved"] as const;

const SLUG = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$/;

type CompanySource = (typeof COMPANY_SOURCES)[number];
type QueryIntent = (typeof QUERY_INTENTS)[number];
type QueryChannel = (typeof QUERY_CHANNELS)[number];
type ProbeKind = (typeof PROBE_KINDS)[number];
type SignalResolution = (typeof SIGNAL_RESOLUTIONS)[number];
type CollectChannel = "hn" | "funding_rss";
type LaneKey = keyof (typeof laneCopy)["en"];
type LoadStatus = "loading" | "ready" | "error";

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

class ApiError extends Error {
  readonly status: number;
  readonly detail: string | null;

  constructor(status: number, detail: string | null) {
    super(`request failed with ${status}`);
    this.status = status;
    this.detail = detail;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isAbort(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

function optionalString(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function stringArray(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((entry): entry is string => typeof entry === "string")
    : [];
}

function optionalNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

async function fetchJson(path: string, init: RequestInit = {}): Promise<unknown> {
  const headers = new Headers(init.headers);
  if (init.body !== undefined) {
    headers.set("content-type", "application/json");
  }
  const response = await fetch(`${API_BASE}${path}`, {
    cache: "no-store",
    ...init,
    headers,
  });
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) {
    const detail = isRecord(body) ? optionalString(body.detail) : null;
    throw new ApiError(response.status, detail);
  }
  return body;
}

function shortId(id: string): string {
  return id.slice(0, 8);
}

function dateLabel(locale: Locale, iso: string): string {
  return formatDate(locale, new Date(iso), { dateStyle: "medium", timeStyle: "short" });
}

function exportHref(path: string, params: Record<string, string | null>): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value) {
      query.set(key, value);
    }
  }
  const suffix = query.toString();
  return `${API_BASE}${path}${suffix ? `?${suffix}` : ""}`;
}

function dashboardHref(locale: Locale, path: string): string {
  return localePath(locale, path);
}

/* ------------------------------------------------------------------ types */

type Company = {
  id: string;
  name: string;
  source: string | null;
  slug: string | null;
  created_at: string;
};

type Signal = {
  id: string;
  channel: string;
  source_url: string;
  source_text: string;
  mentions: string[];
  strength: number;
  resolution: string;
  company_id: string | null;
  company_name: string | null;
  classification: string;
  observed_at: string;
  consumed_at: string | null;
};

type SignalFacets = {
  channels: Record<string, number>;
  resolutions: Record<string, number>;
  companies: Record<string, number>;
};

type SignalPage = {
  items: Signal[];
  next_cursor: string | null;
  facets: SignalFacets;
};

type QueryView = {
  id: string;
  text: string;
  intent: string;
  channel: string;
  filters: Record<string, unknown>;
  priority: number;
  fired_at: string | null;
  yield_count: number;
  cost_decay: number;
  created_at: string;
};

type QueryPage = {
  items: QueryView[];
  next_cursor: string | null;
};

type FireOutcome = {
  query_id: string;
  status: string;
  fired: boolean;
  fired_at: string | null;
  yield_count: number;
  cost_decay: number;
  reason: string | null;
};

type ProbeView = {
  id: string;
  kind: string;
  input_hash: string;
  output: Record<string, unknown>;
  model: string;
  tokens: number | null;
  duration_ms: number | null;
  created_at: string;
  expires_at: string;
};

type ProbePage = {
  items: ProbeView[];
  next_cursor: string | null;
};

type ProbeOutcome = {
  status: string;
  cached: boolean;
  probe: ProbeView | null;
  reason: string | null;
};

type Hunt = {
  run_id: string;
  status: string;
  max_wall_seconds: number;
  max_network_calls: number;
  max_tokens: number;
  tick: {
    max_wall_seconds: number;
    max_network_calls: number;
    max_tokens: number;
    max_search_calls: number;
  };
};

type HuntResult = {
  id: string;
  run_id: string;
  query_id: string | null;
  posting_id: string;
  source: string;
  url: string;
  created_at: string;
};

type HuntResultPage = {
  items: HuntResult[];
  next_cursor: string | null;
};

/* --------------------------------------------------------------- parsers */

function parseCompany(value: unknown): Company | null {
  if (
    !isRecord(value) ||
    typeof value.id !== "string" ||
    typeof value.name !== "string" ||
    typeof value.created_at !== "string"
  ) {
    return null;
  }
  return {
    id: value.id,
    name: value.name,
    source: optionalString(value.source),
    slug: optionalString(value.slug),
    created_at: value.created_at,
  };
}

function parseCompanyList(value: unknown): Company[] | null {
  if (!isRecord(value) || !Array.isArray(value.items)) {
    return null;
  }
  const items: Company[] = [];
  for (const entry of value.items) {
    const company = parseCompany(entry);
    if (!company) {
      return null;
    }
    items.push(company);
  }
  return items;
}

function countMap(value: unknown): Record<string, number> {
  if (!isRecord(value)) {
    return {};
  }
  const result: Record<string, number> = {};
  for (const [key, entry] of Object.entries(value)) {
    if (typeof entry === "number") {
      result[key] = entry;
    }
  }
  return result;
}

function parseSignal(value: unknown): Signal | null {
  if (
    !isRecord(value) ||
    typeof value.id !== "string" ||
    typeof value.channel !== "string" ||
    typeof value.source_url !== "string" ||
    typeof value.source_text !== "string" ||
    typeof value.strength !== "number" ||
    typeof value.resolution !== "string" ||
    typeof value.observed_at !== "string"
  ) {
    return null;
  }
  return {
    id: value.id,
    channel: value.channel,
    source_url: value.source_url,
    source_text: value.source_text,
    mentions: stringArray(value.mentions),
    strength: value.strength,
    resolution: value.resolution,
    company_id: optionalString(value.company_id),
    company_name: optionalString(value.company_name),
    classification: typeof value.classification === "string" ? value.classification : "unknown",
    observed_at: value.observed_at,
    consumed_at: optionalString(value.consumed_at),
  };
}

function parseSignalPage(value: unknown): SignalPage | null {
  if (!isRecord(value) || !Array.isArray(value.items) || !isRecord(value.facets)) {
    return null;
  }
  const items: Signal[] = [];
  for (const entry of value.items) {
    const signal = parseSignal(entry);
    if (!signal) {
      return null;
    }
    items.push(signal);
  }
  return {
    items,
    next_cursor: optionalString(value.next_cursor),
    facets: {
      channels: countMap(value.facets.channels),
      resolutions: countMap(value.facets.resolutions),
      companies: countMap(value.facets.companies),
    },
  };
}

function parseQuery(value: unknown): QueryView | null {
  if (
    !isRecord(value) ||
    typeof value.id !== "string" ||
    typeof value.text !== "string" ||
    typeof value.intent !== "string" ||
    typeof value.channel !== "string"
  ) {
    return null;
  }
  return {
    id: value.id,
    text: value.text,
    intent: value.intent,
    channel: value.channel,
    filters: isRecord(value.filters) ? value.filters : {},
    priority: typeof value.priority === "number" ? value.priority : 0,
    fired_at: optionalString(value.fired_at),
    yield_count: typeof value.yield_count === "number" ? value.yield_count : 0,
    cost_decay: typeof value.cost_decay === "number" ? value.cost_decay : 1,
    created_at: typeof value.created_at === "string" ? value.created_at : "",
  };
}

function parseQueryPage(value: unknown): QueryPage | null {
  if (!isRecord(value) || !Array.isArray(value.items)) {
    return null;
  }
  const items: QueryView[] = [];
  for (const entry of value.items) {
    const query = parseQuery(entry);
    if (!query) {
      return null;
    }
    items.push(query);
  }
  return { items, next_cursor: optionalString(value.next_cursor) };
}

function parseFireOutcome(value: unknown): FireOutcome | null {
  if (
    !isRecord(value) ||
    typeof value.query_id !== "string" ||
    typeof value.status !== "string" ||
    typeof value.fired !== "boolean"
  ) {
    return null;
  }
  return {
    query_id: value.query_id,
    status: value.status,
    fired: value.fired,
    fired_at: optionalString(value.fired_at),
    yield_count: typeof value.yield_count === "number" ? value.yield_count : 0,
    cost_decay: typeof value.cost_decay === "number" ? value.cost_decay : 1,
    reason: optionalString(value.reason),
  };
}

function parseProbe(value: unknown): ProbeView | null {
  if (
    !isRecord(value) ||
    typeof value.id !== "string" ||
    typeof value.kind !== "string" ||
    typeof value.model !== "string" ||
    typeof value.created_at !== "string"
  ) {
    return null;
  }
  return {
    id: value.id,
    kind: value.kind,
    input_hash: typeof value.input_hash === "string" ? value.input_hash : "",
    output: isRecord(value.output) ? value.output : {},
    model: value.model,
    tokens: optionalNumber(value.tokens),
    duration_ms: optionalNumber(value.duration_ms),
    created_at: value.created_at,
    expires_at: typeof value.expires_at === "string" ? value.expires_at : "",
  };
}

function parseProbePage(value: unknown): ProbePage | null {
  if (!isRecord(value) || !Array.isArray(value.items)) {
    return null;
  }
  const items: ProbeView[] = [];
  for (const entry of value.items) {
    const probe = parseProbe(entry);
    if (!probe) {
      return null;
    }
    items.push(probe);
  }
  return { items, next_cursor: optionalString(value.next_cursor) };
}

function parseProbeOutcome(value: unknown): ProbeOutcome | null {
  if (!isRecord(value) || typeof value.status !== "string") {
    return null;
  }
  return {
    status: value.status,
    cached: value.cached === true,
    probe: parseProbe(value.probe),
    reason: optionalString(value.reason),
  };
}

function parseHunt(value: unknown): Hunt | null {
  const tick = isRecord(value) ? value.tick : null;
  if (
    !isRecord(value) ||
    typeof value.run_id !== "string" ||
    typeof value.status !== "string" ||
    typeof value.max_wall_seconds !== "number" ||
    typeof value.max_network_calls !== "number" ||
    typeof value.max_tokens !== "number" ||
    !isRecord(tick)
  ) {
    return null;
  }
  return {
    run_id: value.run_id,
    status: value.status,
    max_wall_seconds: value.max_wall_seconds,
    max_network_calls: value.max_network_calls,
    max_tokens: value.max_tokens,
    tick: {
      max_wall_seconds: typeof tick.max_wall_seconds === "number" ? tick.max_wall_seconds : 0,
      max_network_calls: typeof tick.max_network_calls === "number" ? tick.max_network_calls : 0,
      max_tokens: typeof tick.max_tokens === "number" ? tick.max_tokens : 0,
      max_search_calls: typeof tick.max_search_calls === "number" ? tick.max_search_calls : 0,
    },
  };
}

function parseHuntResult(value: unknown): HuntResult | null {
  if (
    !isRecord(value) ||
    typeof value.id !== "string" ||
    typeof value.run_id !== "string" ||
    typeof value.posting_id !== "string" ||
    typeof value.source !== "string" ||
    typeof value.url !== "string" ||
    typeof value.created_at !== "string"
  ) {
    return null;
  }
  return {
    id: value.id,
    run_id: value.run_id,
    query_id: optionalString(value.query_id),
    posting_id: value.posting_id,
    source: value.source,
    url: value.url,
    created_at: value.created_at,
  };
}

function parseHuntResultPage(value: unknown): HuntResultPage | null {
  if (!isRecord(value) || !Array.isArray(value.items)) {
    return null;
  }
  const items: HuntResult[] = [];
  for (const entry of value.items) {
    const result = parseHuntResult(entry);
    if (!result) {
      return null;
    }
    items.push(result);
  }
  return { items, next_cursor: optionalString(value.next_cursor) };
}

function resolutionVariant(
  resolution: string,
): "default" | "secondary" | "outline" | "destructive" {
  if (resolution === "resolved") {
    return "default";
  }
  if (resolution === "ambiguous") {
    return "secondary";
  }
  return "outline";
}

function resolutionLabel(locale: Locale, resolution: string): string {
  if ((SIGNAL_RESOLUTIONS as readonly string[]).includes(resolution)) {
    return tc(locale, `agent.signals.resolution.${resolution}` as LaneKey);
  }
  return resolution;
}

function signalChannelLabel(locale: Locale, channel: string): string {
  if ((SIGNAL_CHANNELS as readonly string[]).includes(channel)) {
    return tc(locale, `agent.signals.channel.${channel}` as LaneKey);
  }
  return channel;
}

function isIntent(value: string): value is QueryIntent {
  return (QUERY_INTENTS as readonly string[]).includes(value);
}

function isChannel(value: string): value is QueryChannel {
  return (QUERY_CHANNELS as readonly string[]).includes(value);
}

function isProbeKind(value: string): value is ProbeKind {
  return (PROBE_KINDS as readonly string[]).includes(value);
}

/* ------------------------------------------------------------- fragments */

function LoadingBlock({ locale }: { locale: Locale }) {
  return (
    <div className="grid gap-3" role="status" aria-busy="true" aria-live="polite">
      <span className="sr-only">{tc(locale, "agent.loading")}</span>
      <Skeleton className="h-10 w-full max-w-xl" />
      <Skeleton className="h-40 w-full" />
    </div>
  );
}

function ErrorCard({
  locale,
  message,
  onRetry,
  testId,
}: {
  locale: Locale;
  message: string;
  onRetry: () => void;
  testId: string;
}) {
  return (
    <Card role="alert" data-testid={testId}>
      <CardHeader>
        <CardTitle>{tc(locale, "agent.loadErrorTitle")}</CardTitle>
        <CardDescription>{message}</CardDescription>
      </CardHeader>
      <CardFooter>
        <Button onClick={onRetry} className="min-h-11 sm:min-h-8">
          <RefreshCw aria-hidden />
          {tc(locale, "agent.retry")}
        </Button>
      </CardFooter>
    </Card>
  );
}

function CsvLink({
  locale,
  href,
  testId,
}: {
  locale: Locale;
  href: string;
  testId?: string;
}) {
  return (
    <Button asChild variant="outline" className="min-h-11 sm:min-h-8">
      <a href={href} download data-testid={testId}>
        <Download aria-hidden />
        {tc(locale, "agent.exportCsv")}
      </a>
    </Button>
  );
}

function FormError({ children, testId }: { children: string; testId: string }) {
  return (
    <p
      className="flex items-center gap-1.5 text-sm text-destructive"
      role="alert"
      data-testid={testId}
    >
      <CircleAlert className="size-4" aria-hidden />
      {children}
    </p>
  );
}

/* ------------------------------------------------------------- companies */

function CompaniesSection({ locale }: { locale: Locale }) {
  const [status, setStatus] = useState<LoadStatus>("loading");
  const [companies, setCompanies] = useState<Company[]>([]);
  const [reloadToken, setReloadToken] = useState(0);

  const [name, setName] = useState("");
  const [source, setSource] = useState<CompanySource | "none">("none");
  const [slug, setSlug] = useState("");
  const [formError, setFormError] = useState<LaneKey | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState(false);

  const [removing, setRemoving] = useState<Company | null>(null);
  const [removeBusy, setRemoveBusy] = useState(false);
  const [removeError, setRemoveError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    fetchJson("/agent/companies", { signal: controller.signal })
      .then((body) => {
        if (cancelled) {
          return;
        }
        const items = parseCompanyList(body);
        if (!items) {
          setStatus("error");
          return;
        }
        setCompanies(items);
        setStatus("ready");
      })
      .catch((error: unknown) => {
        if (cancelled || isAbort(error)) {
          return;
        }
        setStatus("error");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [reloadToken]);

  const submit = async () => {
    const trimmedName = name.trim();
    const trimmedSlug = slug.trim();
    if (trimmedName === "") {
      setFormError("agent.companies.invalidName");
      return;
    }
    if ((source === "none") !== (trimmedSlug === "")) {
      setFormError("agent.companies.invalidPair");
      return;
    }
    if (source !== "none" && !SLUG.test(trimmedSlug)) {
      setFormError("agent.companies.invalidSlug");
      return;
    }
    setFormError(null);
    setSubmitting(true);
    setSubmitError(false);
    try {
      const body =
        source === "none"
          ? { name: trimmedName }
          : { name: trimmedName, source, slug: trimmedSlug };
      const created = parseCompany(await fetchJson("/agent/companies", {
        method: "POST",
        body: JSON.stringify(body),
      }));
      if (!created) {
        throw new Error("malformed company response");
      }
      setCompanies((previous) => [...previous, created]);
      setName("");
      setSlug("");
      setSource("none");
    } catch {
      setSubmitError(true);
    } finally {
      setSubmitting(false);
    }
  };

  const confirmRemove = async () => {
    if (!removing) {
      return;
    }
    setRemoveBusy(true);
    setRemoveError(false);
    try {
      await fetchJson(`/agent/companies/${removing.id}`, { method: "DELETE" });
      setCompanies((previous) => previous.filter((entry) => entry.id !== removing.id));
      setRemoving(null);
    } catch {
      setRemoveError(true);
    } finally {
      setRemoveBusy(false);
    }
  };

  return (
    <div className="grid gap-6" data-testid="agent-companies">
      <Card>
        <CardHeader>
          <CardTitle>
            <h2 className="text-base font-semibold">{tc(locale, "agent.companies.title")}</h2>
          </CardTitle>
          <CardDescription>{tc(locale, "agent.companies.description")}</CardDescription>
        </CardHeader>
        <CardContent>
          <form
            className="grid gap-4"
            data-testid="agent-companies-form"
            onSubmit={(event) => {
              event.preventDefault();
              void submit();
            }}
          >
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="grid gap-1.5">
                <Label htmlFor="agent-company-name">{tc(locale, "agent.companies.name")}</Label>
                <Input
                  id="agent-company-name"
                  disabled={submitting}
                  value={name}
                  maxLength={200}
                  placeholder={tc(locale, "agent.companies.namePlaceholder")}
                  onChange={(event) => setName(event.target.value)}
                />
              </div>
              <div className="grid gap-1.5">
                <Label htmlFor="agent-company-source">{tc(locale, "agent.companies.source")}</Label>
                <Select dir={locale === "he" ? "rtl" : "ltr"}
                  value={source}
                  disabled={submitting}
                  onValueChange={(value) => {
                    setSource(value as CompanySource | "none");
                    setSlug("");
                    setFormError(null);
                  }}
                >
                  <SelectTrigger
                    id="agent-company-source"
                    className="w-full min-h-11 sm:min-h-8"
                    aria-label={tc(locale, "agent.companies.source")}
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="none">{tc(locale, "agent.companies.sourceNone")}</SelectItem>
                    {COMPANY_SOURCES.map((option) => (
                      <SelectItem key={option} value={option}>
                        {option}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>
            {source !== "none" ? (
              <div className="grid gap-1.5">
                <Label htmlFor="agent-company-slug">{tc(locale, "agent.companies.slug")}</Label>
                <Input
                  id="agent-company-slug"
                  dir="ltr"
                  value={slug}
                  maxLength={100}
                  aria-describedby="agent-slug-example"
                  placeholder={tc(locale, "agent.companies.slugPlaceholder")}
                  disabled={submitting}
                  onChange={(event) => setSlug(event.target.value)}
                />
                <p id="agent-slug-example" className="text-xs text-muted-foreground">
                  {tc(locale, "agent.companies.slugHint")}{" "}
                  <bdi dir="ltr" className="font-mono">
                    {{ greenhouse: "job-boards.greenhouse.io", lever: "jobs.lever.co", ashby: "jobs.ashbyhq.com" }[source]}
                    /<strong>acme</strong>
                  </bdi>
                </p>
              </div>
            ) : null}
            {formError ? (
              <FormError testId="agent-companies-form-error">{tc(locale, formError)}</FormError>
            ) : null}
            {submitError ? (
              <FormError testId="agent-companies-submit-error">
                {tc(locale, "agent.companies.createFailed")}
              </FormError>
            ) : null}
            <div className="flex flex-wrap items-center gap-3">
              <Button type="submit" className="min-h-11 sm:min-h-8" disabled={submitting}>
                <Plus aria-hidden />
                {submitting
                  ? tc(locale, "agent.companies.adding")
                  : tc(locale, "agent.companies.add")}
              </Button>
              {status === "ready" && companies.length === 0 ? (
                <span className="text-sm text-muted-foreground" role="status">
                  {tc(locale, "agent.companies.emptyTitle")}
                </span>
              ) : null}
            </div>
          </form>
        </CardContent>
      </Card>

      {status === "loading" ? <LoadingBlock locale={locale} /> : null}
      {status === "error" ? (
        <ErrorCard
          locale={locale}
          message={tc(locale, "agent.companies.error")}
          onRetry={() => setReloadToken((token) => token + 1)}
          testId="agent-companies-error"
        />
      ) : null}
      {status === "ready" && companies.length > 0 ? (
        <Card>
          <CardHeader>
            <CardTitle>
              <h2 className="text-base font-semibold">
                {tc(locale, "agent.companies.listTitle", { count: companies.length })}
              </h2>
            </CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="grid list-none gap-0 p-0" data-testid="agent-company-list">
              {companies.map((company) => (
                <li
                  key={company.id}
                  className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-3 border-b py-3 last:border-b-0"
                >
                  <div className="grid gap-1">
                    <span className="text-sm font-medium"><bdi>{company.name}</bdi></span>
                    <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                      {company.source && company.slug ? (
                        <Badge variant="secondary">
                          {company.source} · {company.slug}
                        </Badge>
                      ) : (
                        <span>{tc(locale, "agent.companies.noBoard")}</span>
                      )}
                      <span>
                        {tc(locale, "agent.companies.created")}: {dateLabel(locale, company.created_at)}
                      </span>
                    </div>
                  </div>
                  <Button
                    variant="ghost"
                    className="min-h-11 sm:min-h-8"
                    aria-label={tc(locale, "agent.companies.remove", { name: company.name })}
                    onClick={() => {
                      setRemoveError(false);
                      setRemoving(company);
                    }}
                  >
                    <Trash2 aria-hidden />
                  </Button>
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      ) : null}

      <Dialog open={removing !== null} onOpenChange={(open) => (open ? undefined : setRemoving(null))}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {tc(locale, "agent.companies.removeTitle", { name: removing?.name ?? "" })}
            </DialogTitle>
            <DialogDescription>{tc(locale, "agent.companies.removeBody")}</DialogDescription>
          </DialogHeader>
          {removeError ? (
            <FormError testId="agent-companies-remove-error">
              {tc(locale, "agent.companies.removeFailed")}
            </FormError>
          ) : null}
          <DialogFooter>
            <Button
              variant="outline"
              className="min-h-11"
              onClick={() => setRemoving(null)}
            >
              {tc(locale, "agent.companies.removeCancel")}
            </Button>
            <Button
              variant="destructive"
              className="min-h-11"
              disabled={removeBusy}
              onClick={() => void confirmRemove()}
            >
              {tc(locale, "agent.companies.removeConfirm")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

/* --------------------------------------------------------------- signals */

function SignalsSection({ locale }: { locale: Locale }) {
  const [status, setStatus] = useState<LoadStatus>("loading");
  const [page, setPage] = useState<SignalPage | null>(null);
  const [resolution, setResolution] = useState<SignalResolution | "all">("all");
  const [channel, setChannel] = useState<string>("all");
  const [reloadToken, setReloadToken] = useState(0);
  const [moreStatus, setMoreStatus] = useState<"idle" | "loading" | "error">("idle");

  const [consumingId, setConsumingId] = useState<string | null>(null);
  const [consumeError, setConsumeError] = useState<string | null>(null);

  const [collectChannel, setCollectChannel] = useState<CollectChannel>("hn");
  const [collectQuery, setCollectQuery] = useState("");
  const [collectFeed, setCollectFeed] = useState("");
  const [collectState, setCollectState] = useState<
    | { kind: "idle" }
    | { kind: "running" }
    | { kind: "missing" }
    | { kind: "failed" }
    | { kind: "not_configured" }
    | { kind: "empty"; observed: number }
    | { kind: "done"; observed: number; deduplicated: number }
  >({ kind: "idle" });

  const filterParams = useMemo(() => {
    const params: Record<string, string | null> = {
      resolution: resolution === "all" ? null : resolution,
      channel: channel === "all" ? null : channel,
    };
    return params;
  }, [channel, resolution]);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    const query = new URLSearchParams({ limit: String(PAGE_LIMIT) });
    if (resolution !== "all") {
      query.set("resolution", resolution);
    }
    if (channel !== "all") {
      query.set("channel", channel);
    }
    fetchJson(`/agent/signals?${query.toString()}`, { signal: controller.signal })
      .then((body) => {
        if (cancelled) {
          return;
        }
        const next = parseSignalPage(body);
        if (!next) {
          setStatus("error");
          return;
        }
        setPage(next);
        setStatus("ready");
      })
      .catch((error: unknown) => {
        if (cancelled || isAbort(error)) {
          return;
        }
        setStatus("error");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [channel, reloadToken, resolution]);

  const loadMore = async () => {
    if (!page?.next_cursor || moreStatus === "loading") {
      return;
    }
    const query = new URLSearchParams({ limit: String(PAGE_LIMIT), cursor: page.next_cursor });
    if (resolution !== "all") {
      query.set("resolution", resolution);
    }
    if (channel !== "all") {
      query.set("channel", channel);
    }
    setMoreStatus("loading");
    try {
      const next = parseSignalPage(await fetchJson(`/agent/signals?${query.toString()}`));
      if (!next) {
        throw new Error("malformed signals page");
      }
      setPage((previous) =>
        previous
          ? { ...next, items: [...previous.items, ...next.items] }
          : next,
      );
      setMoreStatus("idle");
    } catch {
      setMoreStatus("error");
    }
  };

  const consume = async (signal: Signal) => {
    setConsumingId(signal.id);
    setConsumeError(null);
    try {
      const body = await fetchJson("/agent/signals/consume", {
        method: "POST",
        body: JSON.stringify({ signal_ids: [signal.id] }),
      });
      const items = isRecord(body) && Array.isArray(body.items) ? body.items : [];
      const entry = items
        .map((value) => (isRecord(value) ? value : null))
        .find((value) => value && value.signal_id === signal.id);
      const consumedAt = entry ? optionalString(entry.consumed_at) : null;
      if (!consumedAt) {
        throw new Error("malformed consume response");
      }
      setPage((previous) =>
        previous
          ? {
              ...previous,
              items: previous.items.map((item) =>
                item.id === signal.id ? { ...item, consumed_at: consumedAt } : item,
              ),
            }
          : previous,
      );
    } catch {
      setConsumeError(signal.id);
    } finally {
      setConsumingId(null);
    }
  };

  const collect = async () => {
    const queryValue = collectQuery.trim();
    const feedValue = collectFeed.trim();
    if (
      (collectChannel === "hn" && queryValue === "") ||
      (collectChannel === "funding_rss" && feedValue === "")
    ) {
      setCollectState({ kind: "missing" });
      return;
    }
    setCollectState({ kind: "running" });
    try {
      const body = await fetchJson("/agent/signals/collect", {
        method: "POST",
        body: JSON.stringify(
          collectChannel === "hn"
            ? { channel: "hn", query: queryValue }
            : { channel: "funding_rss", feed: feedValue },
        ),
      });
      if (!isRecord(body) || typeof body.status !== "string") {
        throw new Error("malformed collect response");
      }
      if (body.status === "not_configured") {
        setCollectState({ kind: "not_configured" });
        return;
      }
      const observed = typeof body.observed === "number" ? body.observed : 0;
      const deduplicated = typeof body.deduplicated === "number" ? body.deduplicated : 0;
      if (body.status === "empty" || observed === 0) {
        setCollectState({ kind: "empty", observed });
      } else {
        setCollectState({ kind: "done", observed, deduplicated });
      }
      setReloadToken((token) => token + 1);
    } catch {
      setCollectState({ kind: "failed" });
    }
  };

  return (
    <div className="grid gap-6" data-testid="agent-signals">
      <Card>
        <CardHeader>
          <CardTitle>
            <h2 className="text-base font-semibold">{tc(locale, "agent.signals.collectTitle")}</h2>
          </CardTitle>
          <CardDescription>{tc(locale, "agent.signals.collectDescription")}</CardDescription>
        </CardHeader>
        <CardContent>
          <form
            className="grid gap-4"
            onSubmit={(event) => {
              event.preventDefault();
              void collect();
            }}
          >
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="grid gap-1.5">
                <Label htmlFor="agent-collect-channel">
                  {tc(locale, "agent.signals.collectChannel")}
                </Label>
                <Select dir={locale === "he" ? "rtl" : "ltr"}
                  value={collectChannel}
                  onValueChange={(value) => setCollectChannel(value as CollectChannel)}
                >
                  <SelectTrigger
                    id="agent-collect-channel"
                    className="w-full min-h-11 sm:min-h-8"
                    aria-label={tc(locale, "agent.signals.collectChannel")}
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="hn">{tc(locale, "agent.signals.channel.hn")}</SelectItem>
                    <SelectItem value="funding_rss">
                      {tc(locale, "agent.signals.channel.funding_rss")}
                    </SelectItem>
                  </SelectContent>
                </Select>
              </div>
              {collectChannel === "hn" ? (
                <div className="grid gap-1.5">
                  <Label htmlFor="agent-collect-query">
                    {tc(locale, "agent.signals.collectQuery")}
                  </Label>
                  <Input
                    id="agent-collect-query"
                    value={collectQuery}
                    maxLength={500}
                    onChange={(event) => setCollectQuery(event.target.value)}
                  />
                </div>
              ) : (
                <div className="grid gap-1.5">
                  <Label htmlFor="agent-collect-feed">
                    {tc(locale, "agent.signals.collectFeed")}
                  </Label>
                  <Input
                    id="agent-collect-feed"
                    value={collectFeed}
                    maxLength={2000}
                    inputMode="url"
                    onChange={(event) => setCollectFeed(event.target.value)}
                  />
                </div>
              )}
            </div>
            {collectState.kind === "missing" ? (
              <FormError testId="agent-collect-missing">
                {tc(locale, "agent.signals.collectMissing")}
              </FormError>
            ) : null}
            {collectState.kind === "failed" ? (
              <FormError testId="agent-collect-error">
                {tc(locale, "agent.signals.collectFailed")}
              </FormError>
            ) : null}
            {collectState.kind === "not_configured" ? (
              <p className="text-sm text-muted-foreground" role="status" data-testid="agent-collect-status">
                {tc(locale, "agent.signals.collectNotConfigured")}
              </p>
            ) : null}
            {collectState.kind === "empty" ? (
              <p className="text-sm text-muted-foreground" role="status" data-testid="agent-collect-status">
                {tc(locale, "agent.signals.collectEmpty")}
              </p>
            ) : null}
            {collectState.kind === "done" ? (
              <p className="flex items-center gap-1.5 text-sm" role="status" data-testid="agent-collect-status">
                <CircleCheck className="size-4" aria-hidden />
                {tc(locale, "agent.signals.collectDone", {
                  observed: formatNumber(locale, collectState.observed),
                  deduplicated: formatNumber(locale, collectState.deduplicated),
                })}
              </p>
            ) : null}
            <div>
              <Button
                type="submit"
                className="min-h-11 sm:min-h-8"
                disabled={collectState.kind === "running"}
              >
                <Radio aria-hidden />
                {collectState.kind === "running"
                  ? tc(locale, "agent.signals.collecting")
                  : tc(locale, "agent.signals.collect")}
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      <div className="grid gap-4">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div className="flex flex-wrap items-end gap-3">
            <div className="grid gap-1.5">
              <Label htmlFor="agent-signals-resolution">
                {tc(locale, "agent.signals.filterResolution")}
              </Label>
              <Select dir={locale === "he" ? "rtl" : "ltr"}
                value={resolution}
                onValueChange={(value) => setResolution(value as SignalResolution | "all")}
              >
                <SelectTrigger
                  id="agent-signals-resolution"
                  className="min-h-11 w-44 sm:min-h-8"
                  aria-label={tc(locale, "agent.signals.filterResolution")}
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">{tc(locale, "agent.signals.allResolutions")}</SelectItem>
                  {SIGNAL_RESOLUTIONS.map((option) => (
                    <SelectItem key={option} value={option}>
                      {resolutionLabel(locale, option)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="agent-signals-channel">
                {tc(locale, "agent.signals.filterChannel")}
              </Label>
              <Select dir={locale === "he" ? "rtl" : "ltr"} value={channel} onValueChange={setChannel}>
                <SelectTrigger
                  id="agent-signals-channel"
                  className="min-h-11 w-44 sm:min-h-8"
                  aria-label={tc(locale, "agent.signals.filterChannel")}
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">{tc(locale, "agent.signals.allChannels")}</SelectItem>
                  {SIGNAL_CHANNELS.map((option) => (
                    <SelectItem key={option} value={option}>
                      {signalChannelLabel(locale, option)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>
          {resolution !== "all" || channel !== "all" ? (
            <Button variant="ghost" onClick={() => { setResolution("all"); setChannel("all"); }}>
              {tc(locale, "agent.clearFilters")}
            </Button>
          ) : null}
          <CsvLink
            locale={locale}
            href={exportHref("/agent/signals/export.csv", filterParams)}
            testId="agent-signals-export"
          />
        </div>

        {status === "loading" ? <LoadingBlock locale={locale} /> : null}
        {status === "error" ? (
          <ErrorCard
            locale={locale}
            message={tc(locale, "agent.signals.error")}
            onRetry={() => setReloadToken((token) => token + 1)}
            testId="agent-signals-error"
          />
        ) : null}
        {status === "ready" && page ? (
          <Card>
            <CardHeader>
              <CardTitle>
                <h2 className="text-base font-semibold">{tc(locale, "agent.signals.title")}</h2>
              </CardTitle>
              <CardDescription>{tc(locale, "agent.signals.description")}</CardDescription>
            </CardHeader>
            <CardContent className="grid gap-4">
              {page.items.length === 0 ? (
                <EmptyState
                  icon={Radio}
                  title={tc(locale, "agent.signals.emptyTitle")}
                  description={tc(locale, "agent.signals.emptyBody")}
                />
              ) : (
                <ul className="grid list-none gap-0 p-0" data-testid="agent-signal-list">
                  {page.items.map((signal) => (
                    <li
                      key={signal.id}
                      className="grid gap-3 border-b py-4 last:border-b-0"
                      data-testid="agent-signal"
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant={resolutionVariant(signal.resolution)}>
                          {resolutionLabel(locale, signal.resolution)}
                        </Badge>
                        <span className="text-xs text-muted-foreground">
                          {signalChannelLabel(locale, signal.channel)}
                        </span>
                        <span className="text-xs text-muted-foreground">
                          {tc(locale, "agent.signals.strength", {
                            value: formatNumber(locale, signal.strength, {
                              maximumFractionDigits: 2,
                            }),
                          })}
                        </span>
                        <span className="text-xs text-muted-foreground">
                          {tc(locale, "agent.signals.classification")} ·{" "}
                          {signal.classification === "deterministic" || signal.classification === "model"
                            ? tc(locale, `agent.signals.classification.${signal.classification}`)
                            : signal.classification}
                        </span>
                      </div>
                      <p className="text-sm">{signal.source_text}</p>
                      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-muted-foreground">
                        <span>
                          {signal.company_name ?? tc(locale, "agent.signals.unlinked")}
                        </span>
                        <span>
                          {tc(locale, "agent.signals.observed")}:{" "}
                          {dateLabel(locale, signal.observed_at)}
                        </span>
                        <a
                          href={signal.source_url}
                          target="_blank"
                          rel="noreferrer noopener"
                          className="inline-flex items-center gap-1 underline underline-offset-2"
                        >
                          <ExternalLink className="size-3" aria-hidden />
                          {signal.source_url}
                        </a>
                      </div>
                      {signal.mentions.length > 0 ? (
                        <div className="flex flex-wrap gap-1.5">
                          <span className="text-xs text-muted-foreground">
                            {tc(locale, "agent.signals.mentions")}:
                          </span>
                          {signal.mentions.map((mention) => (
                            <Badge key={mention} variant="outline">
                              {mention}
                            </Badge>
                          ))}
                        </div>
                      ) : null}
                      <div className="flex flex-wrap items-center gap-3">
                        {signal.consumed_at ? (
                          <span className="text-xs text-muted-foreground">
                            {tc(locale, "agent.signals.consumed", {
                              date: dateLabel(locale, signal.consumed_at),
                            })}
                          </span>
                        ) : (
                          <Button
                            variant="outline"
                            className="min-h-11 sm:min-h-8"
                            disabled={consumingId === signal.id}
                            onClick={() => void consume(signal)}
                          >
                            <CircleCheck aria-hidden />
                            {consumingId === signal.id
                              ? tc(locale, "agent.signals.consuming")
                              : tc(locale, "agent.signals.consume")}
                          </Button>
                        )}
                        {consumeError === signal.id ? (
                          <span className="text-sm text-destructive" role="alert">
                            {tc(locale, "agent.signals.consumeFailed")}
                          </span>
                        ) : null}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
              {page.next_cursor ? (
                <div className="flex flex-col items-start gap-2">
                  <Button
                    variant="outline"
                    className="min-h-11 sm:min-h-8"
                    disabled={moreStatus === "loading"}
                    onClick={() => void loadMore()}
                  >
                    {moreStatus === "loading"
                      ? tc(locale, "agent.loadingMore")
                      : tc(locale, "agent.loadMore")}
                  </Button>
                  {moreStatus === "error" ? (
                    <p className="text-sm text-destructive" role="alert">
                      {tc(locale, "agent.signals.error")}
                    </p>
                  ) : null}
                </div>
              ) : null}
            </CardContent>
          </Card>
        ) : null}
      </div>
    </div>
  );
}

/* --------------------------------------------------------------- queries */

function QueryOutcomeLine({
  locale,
  outcome,
}: {
  locale: Locale;
  outcome: FireOutcome;
}) {
  if (outcome.status === "fired") {
    return (
      <p className="flex items-center gap-1.5 text-sm" role="status" data-testid="agent-query-outcome">
        <CircleCheck className="size-4" aria-hidden />
        {tc(locale, "agent.queries.status.fired")}
      </p>
    );
  }
  if (outcome.status === "already_fired") {
    return (
      <p className="text-sm text-muted-foreground" role="status" data-testid="agent-query-outcome">
        {tc(locale, "agent.queries.status.already_fired")}
      </p>
    );
  }
  if (outcome.status === "not_configured") {
    return (
      <p className="text-sm text-muted-foreground" role="status" data-testid="agent-query-outcome">
        {tc(locale, "agent.queries.status.not_configured", {
          reason: outcome.reason ?? "",
        })}
      </p>
    );
  }
  if (outcome.status === "unsupported_channel") {
    return (
      <p className="text-sm text-muted-foreground" role="status" data-testid="agent-query-outcome">
        {tc(locale, "agent.queries.status.unsupported_channel", {
          reason: outcome.reason ?? "",
        })}
      </p>
    );
  }
  return (
    <p className="text-sm text-muted-foreground" role="status" data-testid="agent-query-outcome">
      {outcome.status}
    </p>
  );
}

function QueriesSection({ locale }: { locale: Locale }) {
  const [status, setStatus] = useState<LoadStatus>("loading");
  const [page, setPage] = useState<QueryPage | null>(null);
  const [intentFilter, setIntentFilter] = useState<QueryIntent | "all">("all");
  const [channelFilter, setChannelFilter] = useState<QueryChannel | "all">("all");
  const [reloadToken, setReloadToken] = useState(0);
  const [moreStatus, setMoreStatus] = useState<"idle" | "loading" | "error">("idle");

  const [text, setText] = useState("");
  const [intent, setIntent] = useState<QueryIntent>("seed");
  const [channel, setChannel] = useState<QueryChannel>("web_search");
  const [priority, setPriority] = useState("0");
  const [formError, setFormError] = useState<LaneKey | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState(false);

  const [firingId, setFiringId] = useState<string | null>(null);
  const [outcomes, setOutcomes] = useState<Record<string, FireOutcome>>({});
  const [fireError, setFireError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    const query = new URLSearchParams({ limit: String(PAGE_LIMIT) });
    if (intentFilter !== "all") {
      query.set("intent", intentFilter);
    }
    if (channelFilter !== "all") {
      query.set("channel", channelFilter);
    }
    fetchJson(`/agent/queries?${query.toString()}`, { signal: controller.signal })
      .then((body) => {
        if (cancelled) {
          return;
        }
        const next = parseQueryPage(body);
        if (!next) {
          setStatus("error");
          return;
        }
        setPage(next);
        setStatus("ready");
      })
      .catch((error: unknown) => {
        if (cancelled || isAbort(error)) {
          return;
        }
        setStatus("error");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [channelFilter, intentFilter, reloadToken]);

  const submit = async () => {
    const trimmed = text.trim();
    if (trimmed === "") {
      setFormError("agent.queries.invalidText");
      return;
    }
    if (!/^\d+$/.test(priority.trim()) || Number(priority) > 100) {
      setFormError("agent.queries.invalidPriority");
      return;
    }
    setFormError(null);
    setSubmitting(true);
    setSubmitError(false);
    try {
      const body = await fetchJson("/agent/queries", {
        method: "POST",
        body: JSON.stringify({
          text: trimmed,
          intent,
          channel,
          filters: {},
          priority: Number(priority),
        }),
      });
      if (!isRecord(body) || !Array.isArray(body.items)) {
        throw new Error("malformed query response");
      }
      setText("");
      setPriority("0");
      setReloadToken((token) => token + 1);
    } catch {
      setSubmitError(true);
    } finally {
      setSubmitting(false);
    }
  };

  const loadMore = async () => {
    if (!page?.next_cursor || moreStatus === "loading") {
      return;
    }
    const query = new URLSearchParams({ limit: String(PAGE_LIMIT), cursor: page.next_cursor });
    if (intentFilter !== "all") {
      query.set("intent", intentFilter);
    }
    if (channelFilter !== "all") {
      query.set("channel", channelFilter);
    }
    setMoreStatus("loading");
    try {
      const next = parseQueryPage(await fetchJson(`/agent/queries?${query.toString()}`));
      if (!next) {
        throw new Error("malformed queries page");
      }
      setPage((previous) =>
        previous ? { ...next, items: [...previous.items, ...next.items] } : next,
      );
      setMoreStatus("idle");
    } catch {
      setMoreStatus("error");
    }
  };

  const fire = async (query: QueryView) => {
    setFiringId(query.id);
    setFireError(null);
    try {
      const outcome = parseFireOutcome(
        await fetchJson(`/agent/queries/${query.id}/fire`, { method: "POST" }),
      );
      if (!outcome) {
        throw new Error("malformed fire response");
      }
      setOutcomes((previous) => ({ ...previous, [query.id]: outcome }));
      setPage((previous) =>
        previous
          ? {
              ...previous,
              items: previous.items.map((item) =>
                item.id === query.id
                  ? {
                      ...item,
                      fired_at: outcome.fired_at ?? item.fired_at,
                      yield_count: outcome.yield_count,
                      cost_decay: outcome.cost_decay,
                    }
                  : item,
              ),
            }
          : previous,
      );
    } catch {
      setFireError(query.id);
    } finally {
      setFiringId(null);
    }
  };

  return (
    <div className="grid gap-6" data-testid="agent-queries">
      <Card>
        <CardHeader>
          <CardTitle>
            <h2 className="text-base font-semibold">{tc(locale, "agent.queries.title")}</h2>
          </CardTitle>
          <CardDescription>{tc(locale, "agent.queries.description")}</CardDescription>
        </CardHeader>
        <CardContent>
          <form
            className="grid gap-4"
            onSubmit={(event) => {
              event.preventDefault();
              void submit();
            }}
          >
            <div className="grid gap-1.5">
              <Label htmlFor="agent-query-text">{tc(locale, "agent.queries.text")}</Label>
              <Textarea
                id="agent-query-text"
                value={text}
                maxLength={1000}
                placeholder={tc(locale, "agent.queries.textPlaceholder")}
                onChange={(event) => setText(event.target.value)}
              />
            </div>
            <div className="grid gap-4 sm:grid-cols-3">
              <div className="grid gap-1.5">
                <Label htmlFor="agent-query-intent">{tc(locale, "agent.queries.intent")}</Label>
                <Select dir={locale === "he" ? "rtl" : "ltr"}
                  value={intent}
                  onValueChange={(value) => {
                    if (isIntent(value)) {
                      setIntent(value);
                    }
                  }}
                >
                  <SelectTrigger
                    id="agent-query-intent"
                    className="w-full min-h-11 sm:min-h-8"
                    aria-label={tc(locale, "agent.queries.intent")}
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {QUERY_INTENTS.map((option) => (
                      <SelectItem key={option} value={option}>
                        {tc(locale, `agent.queries.intent.${option}` as LaneKey)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="grid gap-1.5">
                <Label htmlFor="agent-query-channel">{tc(locale, "agent.queries.channel")}</Label>
                <Select dir={locale === "he" ? "rtl" : "ltr"}
                  value={channel}
                  onValueChange={(value) => {
                    if (isChannel(value)) {
                      setChannel(value);
                    }
                  }}
                >
                  <SelectTrigger
                    id="agent-query-channel"
                    className="w-full min-h-11 sm:min-h-8"
                    aria-label={tc(locale, "agent.queries.channel")}
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {QUERY_CHANNELS.map((option) => (
                      <SelectItem key={option} value={option}>
                        {tc(locale, `agent.queries.channel.${option}` as LaneKey)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="grid gap-1.5">
                <Label htmlFor="agent-query-priority">{tc(locale, "agent.queries.priority")}</Label>
                <Input
                  id="agent-query-priority"
                  aria-describedby="agent-query-priority-range"
                  value={priority}
                  inputMode="numeric"
                  onChange={(event) => setPriority(event.target.value)}
                />
                <span id="agent-query-priority-range" className="text-xs text-muted-foreground">
                  <bdi dir="ltr">0 – 100</bdi>
                </span>
              </div>
            </div>
            {formError ? (
              <FormError testId="agent-queries-form-error">{tc(locale, formError)}</FormError>
            ) : null}
            {submitError ? (
              <FormError testId="agent-queries-submit-error">
                {tc(locale, "agent.queries.createFailed")}
              </FormError>
            ) : null}
            <div>
              <Button type="submit" className="min-h-11 sm:min-h-8" disabled={submitting}>
                <Plus aria-hidden />
                {submitting
                  ? tc(locale, "agent.queries.creating")
                  : tc(locale, "agent.queries.create")}
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      <div className="grid gap-4">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div className="flex flex-wrap items-end gap-3">
            <div className="grid gap-1.5">
              <Label htmlFor="agent-queries-intent">
                {tc(locale, "agent.queries.filterIntent")}
              </Label>
              <Select dir={locale === "he" ? "rtl" : "ltr"}
                value={intentFilter}
                onValueChange={(value) =>
                  setIntentFilter(value === "all" || isIntent(value) ? value : "all")
                }
              >
                <SelectTrigger
                  id="agent-queries-intent"
                  className="min-h-11 w-44 sm:min-h-8"
                  aria-label={tc(locale, "agent.queries.filterIntent")}
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">{tc(locale, "agent.queries.all")}</SelectItem>
                  {QUERY_INTENTS.map((option) => (
                    <SelectItem key={option} value={option}>
                      {tc(locale, `agent.queries.intent.${option}` as LaneKey)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="agent-queries-channel">
                {tc(locale, "agent.queries.filterChannel")}
              </Label>
              <Select dir={locale === "he" ? "rtl" : "ltr"}
                value={channelFilter}
                onValueChange={(value) =>
                  setChannelFilter(value === "all" || isChannel(value) ? value : "all")
                }
              >
                <SelectTrigger
                  id="agent-queries-channel"
                  className="min-h-11 w-44 sm:min-h-8"
                  aria-label={tc(locale, "agent.queries.filterChannel")}
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">{tc(locale, "agent.queries.all")}</SelectItem>
                  {QUERY_CHANNELS.map((option) => (
                    <SelectItem key={option} value={option}>
                      {tc(locale, `agent.queries.channel.${option}` as LaneKey)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>
          {intentFilter !== "all" || channelFilter !== "all" ? (
            <Button variant="ghost" onClick={() => { setIntentFilter("all"); setChannelFilter("all"); }}>
              {tc(locale, "agent.clearFilters")}
            </Button>
          ) : null}
          <CsvLink
            locale={locale}
            href={exportHref("/agent/queries/export.csv", {
              intent: intentFilter === "all" ? null : intentFilter,
              channel: channelFilter === "all" ? null : channelFilter,
            })}
            testId="agent-queries-export"
          />
        </div>

        {status === "loading" ? <LoadingBlock locale={locale} /> : null}
        {status === "error" ? (
          <ErrorCard
            locale={locale}
            message={tc(locale, "agent.queries.error")}
            onRetry={() => setReloadToken((token) => token + 1)}
            testId="agent-queries-error"
          />
        ) : null}
        {status === "ready" && page ? (
          <Card>
            <CardHeader>
              <CardTitle>
                <h2 className="text-base font-semibold">{tc(locale, "agent.queries.title")}</h2>
              </CardTitle>
            </CardHeader>
            <CardContent className="grid gap-4">
              {page.items.length === 0 ? (
                <EmptyState
                  icon={Search}
                  title={tc(locale, "agent.queries.emptyTitle")}
                  description={tc(locale, "agent.queries.emptyBody")}
                />
              ) : (
                <ul className="grid list-none gap-0 p-0" data-testid="agent-query-list">
                  {page.items.map((query) => {
                    const outcome = outcomes[query.id];
                    return (
                      <li
                        key={query.id}
                        className="grid gap-2 border-b py-4 last:border-b-0"
                        data-testid="agent-query"
                      >
                        <p className="text-sm font-medium">{query.text}</p>
                        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                          <Badge variant="outline">
                            {isIntent(query.intent) ? tc(locale, `agent.queries.intent.${query.intent}`) : query.intent}
                          </Badge>
                          <Badge variant="secondary">
                            {isChannel(query.channel) ? tc(locale, `agent.queries.channel.${query.channel}`) : query.channel}
                          </Badge>
                          <span>{tc(locale, "agent.queries.priority")}: {query.priority}</span>
                          <span>
                            {query.fired_at
                              ? tc(locale, "agent.queries.fired", {
                                  date: dateLabel(locale, query.fired_at),
                                })
                              : tc(locale, "agent.queries.notFired")}
                          </span>
                          <span>
                            {tc(locale, "agent.queries.yield", {
                              count: formatNumber(locale, query.yield_count),
                            })}
                          </span>
                          <span>
                            {tc(locale, "agent.queries.decay", {
                              value: formatNumber(locale, query.cost_decay, {
                                maximumFractionDigits: 2,
                              }),
                            })}
                          </span>
                        </div>
                        <div className="flex flex-wrap items-center gap-3">
                          <Button
                            variant="outline"
                            className="min-h-11 sm:min-h-8"
                            disabled={firingId === query.id || query.fired_at !== null}
                            onClick={() => void fire(query)}
                          >
                            <Crosshair aria-hidden />
                            {firingId === query.id
                              ? tc(locale, "agent.queries.firing")
                              : tc(locale, "agent.queries.fire")}
                          </Button>
                          {outcome ? <QueryOutcomeLine locale={locale} outcome={outcome} /> : null}
                          {fireError === query.id ? (
                            <span className="text-sm text-destructive" role="alert">
                              {tc(locale, "agent.queries.fireFailed")}
                            </span>
                          ) : null}
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}
              {page.next_cursor ? (
                <div className="flex flex-col items-start gap-2">
                  <Button
                    variant="outline"
                    className="min-h-11 sm:min-h-8"
                    disabled={moreStatus === "loading"}
                    onClick={() => void loadMore()}
                  >
                    {moreStatus === "loading"
                      ? tc(locale, "agent.loadingMore")
                      : tc(locale, "agent.loadMore")}
                  </Button>
                  {moreStatus === "error" ? (
                    <p className="text-sm text-destructive" role="alert">
                      {tc(locale, "agent.queries.error")}
                    </p>
                  ) : null}
                </div>
              ) : null}
            </CardContent>
          </Card>
        ) : null}
      </div>
    </div>
  );
}

/* ---------------------------------------------------------------- probes */

function ProbesSection({ locale }: { locale: Locale }) {
  const [status, setStatus] = useState<LoadStatus>("loading");
  const [page, setPage] = useState<ProbePage | null>(null);
  const [kindFilter, setKindFilter] = useState<ProbeKind | "all">("all");
  const [reloadToken, setReloadToken] = useState(0);
  const [moreStatus, setMoreStatus] = useState<"idle" | "loading" | "error">("idle");

  const [kind, setKind] = useState<ProbeKind>("classify_signal");
  const [payload, setPayload] = useState("{}");
  const [resolving, setResolving] = useState(false);
  const [formError, setFormError] = useState<"invalid" | "failed" | null>(null);
  const [outcome, setOutcome] = useState<ProbeOutcome | null>(null);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    const query = new URLSearchParams({ limit: String(PAGE_LIMIT) });
    if (kindFilter !== "all") {
      query.set("kind", kindFilter);
    }
    fetchJson(`/agent/probes?${query.toString()}`, { signal: controller.signal })
      .then((body) => {
        if (cancelled) {
          return;
        }
        const next = parseProbePage(body);
        if (!next) {
          setStatus("error");
          return;
        }
        setPage(next);
        setStatus("ready");
      })
      .catch((error: unknown) => {
        if (cancelled || isAbort(error)) {
          return;
        }
        setStatus("error");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [kindFilter, reloadToken]);

  const loadMore = async () => {
    if (!page?.next_cursor || moreStatus === "loading") {
      return;
    }
    const query = new URLSearchParams({ limit: String(PAGE_LIMIT), cursor: page.next_cursor });
    if (kindFilter !== "all") {
      query.set("kind", kindFilter);
    }
    setMoreStatus("loading");
    try {
      const next = parseProbePage(await fetchJson(`/agent/probes?${query.toString()}`));
      if (!next) {
        throw new Error("malformed probes page");
      }
      setPage((previous) =>
        previous ? { ...next, items: [...previous.items, ...next.items] } : next,
      );
      setMoreStatus("idle");
    } catch {
      setMoreStatus("error");
    }
  };

  const resolve = async () => {
    let parsed: unknown;
    try {
      parsed = JSON.parse(payload || "{}");
    } catch {
      setFormError("invalid");
      return;
    }
    if (!isRecord(parsed)) {
      setFormError("invalid");
      return;
    }
    setFormError(null);
    setResolving(true);
    setOutcome(null);
    try {
      const result = parseProbeOutcome(
        await fetchJson("/agent/probes/resolve", {
          method: "POST",
          body: JSON.stringify({ kind, payload: parsed }),
        }),
      );
      if (!result) {
        throw new Error("malformed probe response");
      }
      setOutcome(result);
      if (result.status === "answered") {
        setReloadToken((token) => token + 1);
      }
    } catch {
      setFormError("failed");
    } finally {
      setResolving(false);
    }
  };

  return (
    <div className="grid gap-6" data-testid="agent-probes">
      <Card>
        <CardHeader>
          <CardTitle>
            <h2 className="text-base font-semibold">{tc(locale, "agent.probes.title")}</h2>
          </CardTitle>
          <CardDescription>{tc(locale, "agent.probes.description")}</CardDescription>
        </CardHeader>
        <CardContent>
          <form
            className="grid gap-4"
            onSubmit={(event) => {
              event.preventDefault();
              void resolve();
            }}
          >
            <div className="grid gap-1.5">
              <Label htmlFor="agent-probe-kind">{tc(locale, "agent.probes.kind")}</Label>
              <Select dir={locale === "he" ? "rtl" : "ltr"}
                value={kind}
                onValueChange={(value) => {
                  if (isProbeKind(value)) {
                    setKind(value);
                  }
                }}
              >
                <SelectTrigger
                  id="agent-probe-kind"
                  className="w-full min-h-11 sm:min-h-8"
                  aria-label={tc(locale, "agent.probes.kind")}
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {PROBE_KINDS.map((option) => (
                    <SelectItem key={option} value={option}>
                      {tc(locale, `agent.probes.kind.${option}` as LaneKey)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="agent-probe-payload">{tc(locale, "agent.probes.payload")}</Label>
              <Textarea
                id="agent-probe-payload"
                dir="ltr"
                spellCheck={false}
                value={payload}
                rows={5}
                className="font-mono text-xs"
                onChange={(event) => setPayload(event.target.value)}
              />
            </div>
            {formError === "invalid" ? (
              <FormError testId="agent-probe-form-error">
                {tc(locale, "agent.probes.invalidJson")}
              </FormError>
            ) : null}
            {formError === "failed" ? (
              <FormError testId="agent-probe-resolve-error">
                {tc(locale, "agent.probes.resolveFailed")}
              </FormError>
            ) : null}
            {outcome ? (
              <div className="grid gap-2 rounded-lg border p-3 text-sm" role="status" data-testid="agent-probe-outcome">
                {outcome.status === "answered" ? (
                  <>
                    <p className="flex items-center gap-1.5">
                      <CircleCheck className="size-4" aria-hidden />
                      {tc(locale, "agent.probes.answered")}
                      {outcome.cached ? (
                        <Badge variant="secondary">{tc(locale, "agent.probes.cached")}</Badge>
                      ) : null}
                    </p>
                    {outcome.probe ? (
                      <pre dir="ltr" className="overflow-x-auto rounded bg-muted p-2 text-xs">
                        {JSON.stringify(outcome.probe.output, null, 2)}
                      </pre>
                    ) : null}
                  </>
                ) : null}
                {outcome.status === "not_configured" ? (
                  <p className="text-muted-foreground">{tc(locale, "agent.probes.notConfigured")}</p>
                ) : null}
                {outcome.status === "fallback" ? (
                  <p className="text-muted-foreground">{tc(locale, "agent.probes.fallback")}</p>
                ) : null}
                {outcome.status === "error" ? (
                  <p className="text-destructive">{tc(locale, "agent.probes.failed")}</p>
                ) : null}
              </div>
            ) : null}
            <div>
              <Button type="submit" className="min-h-11 sm:min-h-8" disabled={resolving}>
                <FlaskConical aria-hidden />
                {resolving
                  ? tc(locale, "agent.probes.resolving")
                  : tc(locale, "agent.probes.resolve")}
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      <div className="grid gap-4">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div className="grid gap-1.5">
            <Label htmlFor="agent-probes-filter">{tc(locale, "agent.probes.filterKind")}</Label>
            <Select dir={locale === "he" ? "rtl" : "ltr"}
              value={kindFilter}
              onValueChange={(value) =>
                setKindFilter(value === "all" || isProbeKind(value) ? value : "all")
              }
            >
              <SelectTrigger
                id="agent-probes-filter"
                className="min-h-11 w-52 sm:min-h-8"
                aria-label={tc(locale, "agent.probes.filterKind")}
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">{tc(locale, "agent.probes.allKinds")}</SelectItem>
                {PROBE_KINDS.map((option) => (
                  <SelectItem key={option} value={option}>
                    {tc(locale, `agent.probes.kind.${option}` as LaneKey)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          {kindFilter !== "all" ? (
            <Button variant="ghost" onClick={() => { setKindFilter("all"); }}>
              {tc(locale, "agent.clearFilters")}
            </Button>
          ) : null}
          <CsvLink
            locale={locale}
            href={exportHref("/agent/probes/export.csv", {
              kind: kindFilter === "all" ? null : kindFilter,
            })}
            testId="agent-probes-export"
          />
        </div>

        {status === "loading" ? <LoadingBlock locale={locale} /> : null}
        {status === "error" ? (
          <ErrorCard
            locale={locale}
            message={tc(locale, "agent.probes.error")}
            onRetry={() => setReloadToken((token) => token + 1)}
            testId="agent-probes-error"
          />
        ) : null}
        {status === "ready" && page ? (
          <Card>
            <CardContent className="pt-6">
              {page.items.length === 0 ? (
                <EmptyState
                  icon={FlaskConical}
                  title={tc(locale, "agent.probes.emptyTitle")}
                  description={tc(locale, "agent.probes.emptyBody")}
                />
              ) : (
                <ul className="grid list-none gap-0 p-0" data-testid="agent-probe-list">
                  {page.items.map((probe) => (
                    <li key={probe.id} className="grid gap-2 border-b py-4 last:border-b-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant="outline">
                          {isProbeKind(probe.kind)
                            ? tc(locale, `agent.probes.kind.${probe.kind}` as LaneKey)
                            : probe.kind}
                        </Badge>
                        <span className="text-xs text-muted-foreground">
                          {tc(locale, "agent.probes.model")}: {probe.model}
                        </span>
                        {probe.tokens !== null ? (
                          <span className="text-xs text-muted-foreground">
                            {tc(locale, "agent.probes.tokens")}:{" "}
                            {formatNumber(locale, probe.tokens)}
                          </span>
                        ) : null}
                      </div>
                      <pre dir="ltr" className="max-h-48 overflow-auto rounded bg-muted p-2 text-xs">
                        {JSON.stringify(probe.output, null, 2)}
                      </pre>
                      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
                        <span>
                          {tc(locale, "agent.probes.created")}:{" "}
                          {dateLabel(locale, probe.created_at)}
                        </span>
                        {probe.expires_at ? (
                          <span>
                            {tc(locale, "agent.probes.expires")}:{" "}
                            {dateLabel(locale, probe.expires_at)}
                          </span>
                        ) : null}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
              {page.next_cursor ? (
                <div className="flex flex-col items-start gap-2 pt-4">
                  <Button
                    variant="outline"
                    className="min-h-11 sm:min-h-8"
                    disabled={moreStatus === "loading"}
                    onClick={() => void loadMore()}
                  >
                    {moreStatus === "loading"
                      ? tc(locale, "agent.loadingMore")
                      : tc(locale, "agent.loadMore")}
                  </Button>
                  {moreStatus === "error" ? (
                    <p className="text-sm text-destructive" role="alert">
                      {tc(locale, "agent.probes.error")}
                    </p>
                  ) : null}
                </div>
              ) : null}
            </CardContent>
          </Card>
        ) : null}
      </div>
    </div>
  );
}

/* ----------------------------------------------------------------- hunts */

function HuntsSection({ locale }: { locale: Locale }) {
  const [hunt, setHunt] = useState<Hunt | null>(null);
  const [startStatus, setStartStatus] = useState<"idle" | "starting" | "error">("idle");
  const [results, setResults] = useState<HuntResultPage | null>(null);
  const [status, setStatus] = useState<LoadStatus>("loading");
  const [moreStatus, setMoreStatus] = useState<"idle" | "loading" | "error">("idle");
  const [reloadToken, setReloadToken] = useState(0);

  useEffect(() => {
    if (!hunt) {
      return;
    }
    let cancelled = false;
    const controller = new AbortController();
    const runId = hunt.run_id;
    fetchJson(`/agent/hunts/${runId}/results?limit=${PAGE_LIMIT}`, {
      signal: controller.signal,
    })
      .then((body) => {
        if (cancelled) {
          return;
        }
        const next = parseHuntResultPage(body);
        if (!next) {
          setStatus("error");
          return;
        }
        setResults(next);
        setStatus("ready");
      })
      .catch((error: unknown) => {
        if (cancelled || isAbort(error)) {
          return;
        }
        setStatus("error");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [hunt, reloadToken]);

  const start = async () => {
    setStartStatus("starting");
    try {
      const created = parseHunt(await fetchJson("/agent/hunts", { method: "POST" }));
      if (!created) {
        throw new Error("malformed hunt response");
      }
      setHunt(created);
      setStartStatus("idle");
    } catch {
      setStartStatus("error");
    }
  };

  const loadMore = async () => {
    if (!hunt || !results?.next_cursor || moreStatus === "loading") {
      return;
    }
    setMoreStatus("loading");
    try {
      const next = parseHuntResultPage(
        await fetchJson(
          `/agent/hunts/${hunt.run_id}/results?limit=${PAGE_LIMIT}&cursor=${encodeURIComponent(
            results.next_cursor,
          )}`,
        ),
      );
      if (!next) {
        throw new Error("malformed hunt results page");
      }
      setResults((previous) =>
        previous ? { ...next, items: [...previous.items, ...next.items] } : next,
      );
      setMoreStatus("idle");
    } catch {
      setMoreStatus("error");
    }
  };

  return (
    <div className="grid gap-6" data-testid="agent-hunts">
      <Card>
        <CardHeader>
          <CardTitle>
            <h2 className="text-base font-semibold">{tc(locale, "agent.hunts.title")}</h2>
          </CardTitle>
          <CardDescription>{tc(locale, "agent.hunts.description")}</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-4">
          {startStatus === "error" ? (
            <FormError testId="agent-hunts-start-error">
              {tc(locale, "agent.hunts.startFailed")}
            </FormError>
          ) : null}
          <div>
            <Button
              className="min-h-11 sm:min-h-8"
              disabled={startStatus === "starting"}
              onClick={() => void start()}
            >
              <Crosshair aria-hidden />
              {startStatus === "starting"
                ? tc(locale, "agent.hunts.starting")
                : tc(locale, "agent.hunts.start")}
            </Button>
          </div>

          {hunt ? (
            <div className="grid gap-2 rounded-lg border p-3" data-testid="agent-hunt-summary">
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant="secondary">{runLabel(locale, hunt.status)}</Badge>
                <span className="font-mono text-xs text-muted-foreground">
                  {tc(locale, "agent.hunts.run")}: {shortId(hunt.run_id)}
                </span>
              </div>
              <p className="text-sm text-muted-foreground">
                {tc(locale, "agent.hunts.limits", {
                  wall: formatNumber(locale, hunt.max_wall_seconds),
                  network: formatNumber(locale, hunt.max_network_calls),
                  tokens: formatNumber(locale, hunt.max_tokens),
                })}
              </p>
              <p className="text-xs text-muted-foreground">
                {tc(locale, "agent.hunts.tickLimits", {
                  wall: formatNumber(locale, hunt.tick.max_wall_seconds),
                  network: formatNumber(locale, hunt.tick.max_network_calls),
                  tokens: formatNumber(locale, hunt.tick.max_tokens),
                })}
              </p>
            </div>
          ) : (
            <EmptyState
              icon={Crosshair}
              title={tc(locale, "agent.hunts.noneTitle")}
              description={tc(locale, "agent.hunts.noneBody")}
            />
          )}
        </CardContent>
      </Card>

      {hunt ? (
        <div className="grid gap-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-base font-semibold">{tc(locale, "agent.hunts.resultsTitle")}</h2>
              <p className="text-sm text-muted-foreground">
                {tc(locale, "agent.hunts.resultsDescription")}
              </p>
            </div>
            <CsvLink
              locale={locale}
              href={`${API_BASE}/agent/hunts/${hunt.run_id}/results/export.csv`}
              testId="agent-hunts-export"
            />
          </div>

          {status === "loading" ? <LoadingBlock locale={locale} /> : null}
          {status === "error" ? (
            <ErrorCard
              locale={locale}
              message={tc(locale, "agent.hunts.resultsError")}
              onRetry={() => setReloadToken((token) => token + 1)}
              testId="agent-hunts-error"
            />
          ) : null}
          {status === "ready" && results ? (
            <Card>
              <CardContent className="pt-6">
                {results.items.length === 0 ? (
                  <EmptyState
                    icon={Crosshair}
                    title={tc(locale, "agent.hunts.resultsEmptyTitle")}
                    description={tc(locale, "agent.hunts.resultsEmptyBody")}
                  />
                ) : (
                  <div className="overflow-x-auto">
                    <Table className="agent-responsive">
                      <TableHeader>
                        <TableRow>
                          <TableHead>{tc(locale, "agent.hunts.columnSource")}</TableHead>
                          <TableHead>{tc(locale, "agent.hunts.columnUrl")}</TableHead>
                          <TableHead>{tc(locale, "agent.hunts.columnQuery")}</TableHead>
                          <TableHead>{tc(locale, "agent.hunts.columnCreated")}</TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {results.items.map((result) => (
                          postingLink(result.source, result.url) && <TableRow key={result.id}>
                            <TableCell data-label={tc(locale, "agent.hunts.columnSource")}>
                              <SourceCredit source={result.source} url={result.url} />
                            </TableCell>
                            <TableCell data-label={tc(locale, "agent.hunts.columnUrl")}>
                              <a
                                href={result.url}
                                target="_blank"
                                rel={linkRel(result.url)}
                                className="inline-flex items-center gap-1 underline underline-offset-2"
                                aria-label={tc(locale, "agent.hunts.openPosting", {
                                  id: shortId(result.posting_id),
                                })}
                              >
                                <ExternalLink className="size-3" aria-hidden />
                                {result.url}
                              </a>
                            </TableCell>
                            <TableCell data-label={tc(locale, "agent.hunts.columnQuery")} className="font-mono text-xs">
                              {result.query_id ? shortId(result.query_id) : "—"}
                            </TableCell>
                            <TableCell data-label={tc(locale, "agent.hunts.columnCreated")}>{dateLabel(locale, result.created_at)}</TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </div>
                )}
                {results.next_cursor ? (
                  <div className="flex flex-col items-start gap-2 pt-4">
                    <Button
                      variant="outline"
                      className="min-h-11 sm:min-h-8"
                      disabled={moreStatus === "loading"}
                      onClick={() => void loadMore()}
                    >
                      {moreStatus === "loading"
                        ? tc(locale, "agent.loadingMore")
                        : tc(locale, "agent.loadMore")}
                    </Button>
                    {moreStatus === "error" ? (
                      <p className="text-sm text-destructive" role="alert">
                        {tc(locale, "agent.hunts.resultsError")}
                      </p>
                    ) : null}
                  </div>
                ) : null}
              </CardContent>
            </Card>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ page */

type TabId = "companies" | "signals" | "queries" | "probes" | "hunts";

export default function AgentDataPage({
  locale,
  embedded = false,
}: {
  locale: Locale;
  embedded?: boolean;
}) {
  const account = useAccount();
  const [tab, setTab] = useState<TabId>("companies");

  const sections = [
    { id: "companies", key: "agent.tabCompanies", icon: Building2, component: CompaniesSection },
    { id: "signals", key: "agent.tabSignals", icon: Radio, component: SignalsSection },
    { id: "queries", key: "agent.tabQueries", icon: Search, component: QueriesSection },
    { id: "probes", key: "agent.tabProbes", icon: FlaskConical, component: ProbesSection },
    { id: "hunts", key: "agent.tabHunts", icon: Crosshair, component: HuntsSection },
  ] as const;
  const Section = (sections.find(({ id }) => id === tab) ?? sections[0]).component;
  const body = (
    <div className="agent-surface" data-testid="agent-page">
      {!embedded ? (
        <header className="grid gap-2">
          <h1 className="text-2xl font-semibold tracking-tight">{tc(locale, "agent.title")}</h1>
          <p className="max-w-prose text-sm text-muted-foreground">{tc(locale, "agent.lede")}</p>
        </header>
      ) : null}
      <div className="flex flex-wrap items-center gap-3">
        <Label htmlFor="agent-section">{tc(locale, "agent.section")}</Label>
        <Select dir={locale === "he" ? "rtl" : "ltr"} value={tab} onValueChange={(value) => setTab(value as TabId)}>
          <SelectTrigger id="agent-section" className="min-w-44">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {sections.map(({ id, key, icon: Icon }) => (
              <SelectItem value={id} key={id}>
                <Icon aria-hidden />
                {tc(locale, key)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <Section locale={locale} />
    </div>
  );

  if (embedded) {
    return body;
  }

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={dashboardHref(locale, "/agent")}
    >
      {body}
    </AppShell>
  );
}
