import { API_BASE } from "@/lib/api-base";

export type OnboardingStep = "profile" | "sources" | "ai";
export type OnboardingSearchMode = "manual" | "auto" | "keep";
export type OnboardingProvider = "none" | "ollama" | "openai" | "anthropic" | "google";
export type WorkMode = "remote" | "hybrid" | "onsite";
export type SalaryPeriod = "year" | "month" | "hour";
export type SourceName = "greenhouse" | "lever" | "ashby" | "remoteok";

export const ONBOARDING_STEPS: readonly OnboardingStep[] = ["profile", "sources", "ai"];
export const SOURCE_NAMES: readonly SourceName[] = [
  "greenhouse",
  "lever",
  "ashby",
  "remoteok",
];
/** Listed so a stored choice stays visible, but cannot be turned on. */
export const UNAVAILABLE_SOURCES: ReadonlySet<SourceName> = new Set(["ashby"]);
export const LLM_PROVIDERS: readonly OnboardingProvider[] = [
  "none",
  "ollama",
  "openai",
  "anthropic",
  "google",
];
export const MAX_FILES = 6;
export const MAX_FILE_BYTES = 10 * 1024 * 1024;
export const MAX_TOTAL_BYTES = 10 * 1024 * 1024;
export const SUPPORTED_EXTENSIONS = [".pdf", ".docx", ".rtf", ".md", ".txt"] as const;

export type Salary = {
  minimum: number;
  maximum: number | null;
  currency: string;
  period: SalaryPeriod;
};

export type CandidateProfile = {
  full_name: string | null;
  headline: string | null;
  seniority: string | null;
  role_titles: string[];
  locations: string[];
  work_modes: WorkMode[];
  skills: string[];
  summary: string | null;
  salary: Salary | null;
  equity: { minimum_percent: number; required: boolean } | null;
  dealbreakers: string[];
};

export type OnboardingError = {
  code: string;
  message: string;
  file?: string | null;
};

export type ProfileFieldError = {
  loc: (string | number)[];
  msg: string;
  type: string;
};

export type OnboardingFileInfo = {
  name: string;
  media_type: string;
  size: number;
};

export type OnboardingDraft = {
  current_step: OnboardingStep;
  files: OnboardingFileInfo[];
  extracted: CandidateProfile | null;
  profile_version: number | null;
  paste_text: string | null;
  completed_steps: OnboardingStep[];
  skipped_steps: OnboardingStep[];
  llm_provider: OnboardingProvider | null;
  llm_model: string | null;
  provider_selected: boolean;
  sources: Partial<Record<SourceName, boolean>>;
  extraction_status: "none" | "ok" | "recovery";
  recovery: string[];
  errors: OnboardingError[];
};

export type OnboardingSettings = {
  sources: Record<SourceName, boolean>;
  auto_pipeline: boolean;
  onboarding: {
    initialized: boolean;
    completed_steps: OnboardingStep[];
    skipped_steps: OnboardingStep[];
    llm_provider: OnboardingProvider | null;
    llm_model: string | null;
  };
};

export type OnboardingStatus = {
  initialized: boolean;
  ready: boolean;
  needs_onboarding: boolean;
  sample_data: boolean;
  sample_profile: CandidateProfile | null;
  draft: OnboardingDraft | null;
  recovery: string[];
  profile: CandidateProfile | null;
  profile_version: number | null;
  settings: OnboardingSettings | null;
};

export type CommitBody = {
  profile?: CandidateProfile;
  sources?: Partial<Record<SourceName, boolean>>;
  search_mode?: OnboardingSearchMode;
  provider?: OnboardingProvider;
  model?: string | null;
  completed_steps?: OnboardingStep[];
  skipped_steps?: OnboardingStep[];
  expected_profile_version?: number;
  complete: boolean;
};

export type ExtractBody = {
  files?: { name: string; content_base64: string }[];
  text?: string;
  provider?: OnboardingProvider;
  model?: string | null;
} & (
  | { confirm_remote_cv?: never; remote_cv_consent_for?: never }
  | { confirm_remote_cv: true; remote_cv_consent_for: RemoteCvConsentTarget }
);

export class OnboardingRequestError extends Error {
  readonly status: number;
  readonly code: string | null;
  readonly detail: unknown;
  readonly errors: OnboardingError[];
  readonly fieldErrors: ProfileFieldError[];

  constructor(
    status: number,
    code: string | null,
    detail: unknown,
    errors: OnboardingError[] = [],
    fieldErrors: ProfileFieldError[] = [],
  ) {
    super(code ?? `onboarding request failed with ${status}`);
    this.name = "OnboardingRequestError";
    this.status = status;
    this.code = code;
    this.detail = detail;
    this.errors = errors;
    this.fieldErrors = fieldErrors;
  }
}

export const REQUEST_TIMEOUT_MS = 15_000;

type RequestOptions = {
  signal?: AbortSignal | null;
  timeoutMs?: number | null;
};

function detailErrors(detail: unknown): OnboardingError[] {
  const object = detailRecord(detail);
  const raw = object?.errors;
  if (!Array.isArray(raw)) {
    return [];
  }
  const errors: OnboardingError[] = [];
  for (const entry of raw) {
    const record = detailRecord(entry);
    if (record === null || typeof record.code !== "string") {
      continue;
    }
    errors.push({
      code: record.code,
      message: typeof record.message === "string" ? record.message : "",
      file: typeof record.file === "string" ? record.file : null,
    });
  }
  return errors;
}

function detailFieldErrors(detail: unknown): ProfileFieldError[] {
  const object = detailRecord(detail);
  const raw = object?.errors;
  if (!Array.isArray(raw)) {
    return [];
  }
  const fieldErrors: ProfileFieldError[] = [];
  for (const entry of raw) {
    const record = detailRecord(entry);
    if (record === null || !Array.isArray(record.loc)) {
      continue;
    }
    const loc = record.loc.filter(
      (part): part is string | number =>
        typeof part === "string" || typeof part === "number",
    );
    if (loc.length === 0) {
      continue;
    }
    fieldErrors.push({
      loc,
      msg: typeof record.msg === "string" ? record.msg : "",
      type: typeof record.type === "string" ? record.type : "",
    });
  }
  return fieldErrors;
}

function detailRecord(detail: unknown): Record<string, unknown> | null {
  if (typeof detail !== "object" || detail === null) {
    return null;
  }
  return detail as Record<string, unknown>;
}

function statusFrom(body: unknown): OnboardingStatus {
  const record = detailRecord(body);
  if (
    record === null ||
    typeof record.initialized !== "boolean" ||
    typeof record.needs_onboarding !== "boolean"
  ) {
    throw new OnboardingRequestError(502, "invalid_status", body);
  }
  return body as OnboardingStatus;
}

async function onboardingRequest(
  action: string,
  init: RequestInit,
  options: RequestOptions = {},
): Promise<OnboardingStatus> {
  const { signal = null, timeoutMs = REQUEST_TIMEOUT_MS } = options;
  const controller = new AbortController();
  let timedOut = false;
  const abort = () => controller.abort();
  if (signal !== null) {
    if (signal.aborted) {
      controller.abort();
    } else {
      signal.addEventListener("abort", abort, { once: true });
    }
  }
  const timer =
    timeoutMs === null
      ? null
      : setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, timeoutMs);

  let response: Response;
  try {
    response = await fetch(`${API_BASE}/onboarding/${action}`, {
      cache: "no-store",
      ...init,
      signal: controller.signal,
    });
  } catch (error) {
    if (timedOut) {
      throw new OnboardingRequestError(0, "timeout", null);
    }
    throw error;
  } finally {
    if (timer !== null) {
      clearTimeout(timer);
    }
    signal?.removeEventListener("abort", abort);
  }

  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) {
    const detail = detailRecord(body)?.detail;
    const detailObject = detailRecord(detail);
    const code =
      typeof detailObject?.error === "string"
        ? detailObject.error
        : typeof detail === "string"
          ? detail
          : null;
    throw new OnboardingRequestError(
      response.status,
      code,
      detail,
      detailErrors(detail),
      detailFieldErrors(detail),
    );
  }
  return statusFrom(body);
}

type FreeModelRecommendation = {
  models: { id: string; context_length: number }[];
  recommended_model: string;
  key: {
    limit_usd: number | null;
    limit_remaining_usd: number | null;
    requests_today: number;
    requests_per_minute: number;
  };
};

type StartError = "catalogUnavailable" | "keyUnauthorized" | "keyUnreachable" | "saveFailed";
export type StartStatus =
  | { kind: "idle" | "checking" | "invalid" }
  | { kind: "error"; message: StartError }
  | { kind: "ready"; recommendation: FreeModelRecommendation };

export function isFreeModelId(id: string): boolean {
  return /^[A-Za-z0-9][A-Za-z0-9._/-]{0,114}:free$/.test(id);
}

function parseFreeRecommendation(body: unknown): FreeModelRecommendation | null {
  const root = detailRecord(body);
  const key = detailRecord(root?.key);
  if (!root || !key || !Array.isArray(root.models) || typeof root.recommended_model !== "string") {
    return null;
  }
  const models: FreeModelRecommendation["models"] = [];
  for (const entry of root.models) {
    const model = detailRecord(entry);
    if (
      !model || typeof model.id !== "string" || !isFreeModelId(model.id) || model.tools !== true ||
      typeof model.context_length !== "number" || !Number.isSafeInteger(model.context_length) ||
      model.context_length <= 0
    ) return null;
    models.push({ id: model.id, context_length: model.context_length });
  }
  if (!models.some(({ id }) => id === root.recommended_model)) return null;
  const { requests_today, requests_per_minute } = key;
  if (
    typeof requests_today !== "number" || !Number.isSafeInteger(requests_today) || requests_today < 0 ||
    typeof requests_per_minute !== "number" || !Number.isSafeInteger(requests_per_minute) ||
    requests_per_minute < 0
  ) return null;
  return {
    models,
    recommended_model: root.recommended_model,
    key: {
      requests_today,
      requests_per_minute,
      limit_usd: typeof key.limit_usd === "number" ? key.limit_usd : null,
      limit_remaining_usd: typeof key.limit_remaining_usd === "number" ? key.limit_remaining_usd : null,
    },
  };
}

/** A failed check leaves the saved provider, key and model untouched. */
export async function startFreeModel(apiKey: string): Promise<
  { kind: "error"; message: StartError } |
  { kind: "ready"; recommendation: FreeModelRecommendation; settings: unknown }
> {
  const options = {
    cache: "no-store" as const,
    headers: { "content-type": "application/json" },
  };
  let message: StartError = "catalogUnavailable";
  try {
    const check = await fetch(`${API_BASE}/llm/recommend`, {
      ...options, method: "POST", body: JSON.stringify({ api_key: apiKey }),
    });
    if (!check.ok) return { kind: "error", message };
    const body: unknown = await check.json();
    const key = detailRecord(detailRecord(body)?.key);
    if (key?.status === "unauthorized") return { kind: "error", message: "keyUnauthorized" };
    if (key?.status !== "ok" || key.checked !== true || key.configured !== true) {
      return { kind: "error", message: "keyUnreachable" };
    }
    const recommendation = parseFreeRecommendation(body);
    if (!recommendation) return { kind: "error", message };
    message = "saveFailed";
    const saved = await fetch(`${API_BASE}/llm/settings`, {
      ...options, method: "PUT",
      body: JSON.stringify({
        provider: "own_key", api_key: apiKey, model: recommendation.recommended_model,
        reasoning: "off",
      }),
    });
    if (!saved.ok) return { kind: "error", message };
    const settings: unknown = await saved.json();
    const view = parseStoredModel(settings);
    if (!view || view.provider !== "own_key" || view.model !== recommendation.recommended_model) {
      return { kind: "error", message };
    }
    return { kind: "ready", recommendation, settings };
  } catch {
    return { kind: "error", message };
  }
}

/** These are saved API identifiers, not the legacy onboarding select labels. */
const LOCAL_STORED_PROVIDERS: ReadonlySet<string> = new Set(["local", "apple_local"]);
const REMOTE_STORED_PROVIDERS: ReadonlySet<string> = new Set([
  "own_key",
  "openai_compatible",
  "anthropic_compatible",
  "huggingface",
  "cloudflare_workers_ai",
]);

/** Where reading the CV would send it. Never include credentials. */
export type ModelTarget = {
  provider: string;
  model: string | null;
  custom_base_url?: string;
  cloudflare_account_id?: string;
};

export type RemoteCvConsentTarget = ModelTarget & { model: string; updated_at: string };
export type StoredModel =
  | (ModelTarget & { remote: false })
  | (RemoteCvConsentTarget & { remote: true });

/**
 * Read the non-secret view returned by GET /api/llm/settings.
 *
 * - a usable stored model: `StoredModel` (`remote` says whether the CV text
 *   would leave this device);
 * - nothing usable stored ("none", a remote provider without a key, a local model
 *   without an endpoint): `null`;
 * - anything that does not look like that view: `undefined` (unknown).
 */
export function parseStoredModel(body: unknown): StoredModel | null | undefined {
  const record = detailRecord(body);
  if (
    record === null ||
    typeof record.provider !== "string" ||
    typeof record.api_key_configured !== "boolean"
  ) {
    return undefined;
  }
  const provider = record.provider;
  if (provider === "none") {
    return null;
  }
  const remote = REMOTE_STORED_PROVIDERS.has(provider);
  if (!remote && !LOCAL_STORED_PROVIDERS.has(provider)) {
    return undefined;
  }
  if (record.model !== null && typeof record.model !== "string") {
    return undefined;
  }
  const model = typeof record.model === "string" ? record.model.trim() || null : null;
  if (remote && !record.api_key_configured) {
    return null;
  }
  if (
    provider === "local" &&
    (model === null || typeof record.local_base_url !== "string" || !record.local_base_url.trim())
  ) {
    return null;
  }
  if (!remote) {
    return { provider, model, remote: false };
  }
  if (typeof record.updated_at !== "string" || !Number.isFinite(Date.parse(record.updated_at))) {
    return undefined;
  }
  // Keep the original precision. Converting to a Date would lose microseconds.
  const updated_at = record.updated_at;
  if (model === null) {
    return undefined;
  }
  if (
    provider === "cloudflare_workers_ai" &&
    (typeof record.cloudflare_account_id !== "string" || !record.cloudflare_account_id.trim())
  ) {
    return null;
  }
  if (provider === "openai_compatible" || provider === "anthropic_compatible") {
    if (typeof record.custom_base_url !== "string" || !record.custom_base_url.trim()) {
      return null;
    }
    try {
      const endpoint = new URL(record.custom_base_url);
      if (
        !["http:", "https:"].includes(endpoint.protocol) ||
        endpoint.username || endpoint.password || endpoint.search || endpoint.hash ||
        !["", "/v1"].includes(endpoint.pathname.replace(/\/$/, ""))
      ) {
        return undefined;
      }
      return { provider, model, remote, updated_at, custom_base_url: record.custom_base_url };
    } catch {
      return undefined;
    }
  }
  if (provider === "cloudflare_workers_ai" && typeof record.cloudflare_account_id === "string") {
    return { provider, model, remote, updated_at, cloudflare_account_id: record.cloudflare_account_id };
  }
  return { provider, model, remote, updated_at };
}

/**
 * Best-effort read of the stored model. Never throws; `undefined` means the
 * answer is unknown (request failed or unrecognised), so callers must not
 * assume nothing leaves this device.
 */
export async function getStoredModel(
  signal?: AbortSignal,
): Promise<StoredModel | null | undefined> {
  try {
    const response = await fetch(`${API_BASE}/llm/settings`, {
      cache: "no-store",
      signal,
    });
    if (!response.ok) {
      return undefined;
    }
    return parseStoredModel(await response.json());
  } catch {
    return undefined;
  }
}

export function getOnboardingStatus(signal?: AbortSignal): Promise<OnboardingStatus> {
  return onboardingRequest("draft", { method: "GET" }, { signal });
}

export function extractOnboarding(
  body: ExtractBody,
  signal?: AbortSignal,
): Promise<OnboardingStatus> {
  return onboardingRequest(
    "extract",
    {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    },
    { signal, timeoutMs: null },
  );
}

export function commitOnboarding(body: CommitBody): Promise<OnboardingStatus> {
  return onboardingRequest("commit", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function skipOnboarding(
  steps: OnboardingStep[],
): Promise<OnboardingStatus> {
  return onboardingRequest("skip", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ steps }),
  });
}

export function resetOnboarding(): Promise<OnboardingStatus> {
  return onboardingRequest("reset", { method: "POST" });
}

export function conflictVersionOf(error: OnboardingRequestError): number | null {
  if (error.code !== "profile_version_conflict") {
    return null;
  }
  const detail = detailRecord(error.detail);
  const version = detail?.current_version;
  return typeof version === "number" ? version : null;
}

export function pendingVersionOf(error: OnboardingRequestError): number | null {
  if (error.code !== "onboarding_settings_pending" && error.code !== "onboarding_schedule_pending") {
    return null;
  }
  const detail = detailRecord(error.detail);
  const version = detail?.profile_version;
  return typeof version === "number" ? version : null;
}

function decodedBase64Size(encoded: string): number {
  if (encoded.length % 4 !== 0) {
    return Math.floor((encoded.length * 3) / 4) + 1;
  }
  const padding = encoded.endsWith("==") ? 2 : encoded.endsWith("=") ? 1 : 0;
  return (encoded.length * 3) / 4 - padding;
}

export type ClientFileIssue =
  | { code: "too_many_files" }
  | { code: "unsupported_type"; file: string }
  | { code: "empty"; file: string }
  | { code: "too_large"; file: string }
  | { code: "total_too_large" };

export function validateSelectedFiles(
  existing: File[],
  incoming: File[],
): { accepted: File[]; issues: ClientFileIssue[] } {
  const issues: ClientFileIssue[] = [];
  const combined = [...existing, ...incoming];
  if (combined.length > MAX_FILES) {
    return { accepted: existing, issues: [{ code: "too_many_files" }] };
  }
  let total = 0;
  for (const file of combined) {
    total += file.size;
    if (file.size === 0) {
      issues.push({ code: "empty", file: file.name });
      continue;
    }
    if (file.size > MAX_FILE_BYTES) {
      issues.push({ code: "too_large", file: file.name });
      continue;
    }
    const lower = file.name.toLowerCase();
    if (!SUPPORTED_EXTENSIONS.some((extension) => lower.endsWith(extension))) {
      issues.push({ code: "unsupported_type", file: file.name });
    }
  }
  if (issues.length > 0) {
    return { accepted: existing, issues };
  }
  if (total > MAX_TOTAL_BYTES) {
    return { accepted: existing, issues: [{ code: "total_too_large" }] };
  }
  return { accepted: combined, issues };
}

export async function fileToBase64(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  const chunk = 0x8000;
  let binary = "";
  for (let index = 0; index < bytes.length; index += chunk) {
    binary += String.fromCharCode(...bytes.subarray(index, index + chunk));
  }
  const encoded = btoa(binary);
  // The bound mirrors the server's decoded-size guard without decoding again.
  if (decodedBase64Size(encoded) !== bytes.length) {
    throw new OnboardingRequestError(0, "unreadable", null);
  }
  return encoded;
}
