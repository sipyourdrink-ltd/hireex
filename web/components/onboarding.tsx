"use client";

import { ArrowLeft, ArrowRight, Check, FileUp } from "lucide-react";
import { NativeSelect } from "@/components/ui/native-select";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";

import { AppShell } from "@/components/app-shell";
import { ProfileHelp } from "@/components/profile-help";
import { Checkbox } from "@/components/ui/checkbox";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import companyCopy from "@/messages/lanes/company-pack.json";
import onboardingPathCopy from "@/messages/lanes/onboarding-path.json";
import wave3Copy from "@/messages/lanes/wave3.json";
import { t, localePath, type Locale, type MessageKey, type MessageValues } from "@/i18n";
import { API_BASE } from "@/lib/api-base";
import { useAccount } from "@/lib/account";
import { useDemoMode } from "@/lib/use-demo-mode";
import { demoCopyFor } from "@/lib/demo-copy";
import { ExperienceSwitch } from "@/components/experience-switch";
import { experienceCopy } from "@/lib/experience";
import { useExperience } from "@/lib/use-experience";
import {
  LLM_PROVIDERS,
  ONBOARDING_STEPS,
  SOURCE_NAMES,
  UNAVAILABLE_SOURCES,
  SUPPORTED_EXTENSIONS,
  OnboardingRequestError,
  commitOnboarding,
  conflictVersionOf,
  extractOnboarding,
  pendingVersionOf,
  fileToBase64,
  getOnboardingStatus,
  getStoredModel,
  resetOnboarding,
  skipOnboarding,
  validateSelectedFiles,
  type CandidateProfile,
  type ClientFileIssue,
  type CommitBody,
  type ModelTarget,
  type OnboardingError,
  type OnboardingProvider,
  type OnboardingStatus,
  type OnboardingStep,
  type ProfileFieldError,
  type Salary,
  type SalaryPeriod,
  type SourceName,
  type StoredModel,
  type WorkMode,
} from "@/lib/onboarding";

type Screen = "loading" | "error" | "flow" | "completed";
type DraftState = "idle" | "saving" | "saved" | "error" | "blocked";
type Busy = "extract" | "skip" | "skipAll" | "finish" | "reset" | "rebase" | null;

const DEFAULT_OWN_KEY_MODEL = "deepseek/deepseek-v4.1-flash-1017";
const OPENROUTER_KEYS_PAGE =
  "https://openrouter.ai/sign-in?redirect_url=%2Fworkspace-redirect%2Fkeys";

type StartCopyKey = keyof (typeof onboardingPathCopy)["en"];
type Wave3CopyKey = keyof (typeof wave3Copy)["en"];

type RecommendedModel = {
  id: string;
  context_length: number;
};

type KeyAllowance = {
  checked: boolean;
  status: "ok" | "unauthorized" | "unreachable" | "not_configured";
  limit_usd: number | null;
  limit_remaining_usd: number | null;
  requests_today: number;
  requests_per_minute: number;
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
  | { kind: "error" }
  | { kind: "ready"; catalog: boolean };

function tp(locale: Locale, key: StartCopyKey, values: MessageValues = {}): string {
  const catalog = onboardingPathCopy[locale] as Partial<Record<StartCopyKey, string>>;
  const template = catalog[key] ?? onboardingPathCopy.en[key];
  return template.replace(/\{(\w+)\}/g, (_match, name: string) =>
    String(values[name] ?? ""),
  );
}

function tw(locale: Locale, key: Wave3CopyKey, values: MessageValues = {}): string {
  const catalog = wave3Copy[locale] as Partial<Record<Wave3CopyKey, string>>;
  const template = catalog[key] ?? wave3Copy.en[key];
  return template.replace(/\{(\w+)\}/g, (_match, name: string) =>
    String(values[name] ?? ""),
  );
}

function finiteNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function recordOf(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function parseRecommendation(body: unknown): Recommendation | null {
  const root = recordOf(body);
  const key = recordOf(root?.key);
  if (!root || !key || !Array.isArray(root.models)) {
    return null;
  }
  const models: RecommendedModel[] = [];
  for (const entry of root.models) {
    const model = recordOf(entry);
    if (!model || typeof model.id !== "string" || typeof model.context_length !== "number") {
      return null;
    }
    models.push({ id: model.id, context_length: model.context_length });
  }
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
    recommended_model: typeof root.recommended_model === "string" ? root.recommended_model : null,
    key: {
      checked: key.checked === true,
      status,
      limit_usd: finiteNumber(key.limit_usd),
      limit_remaining_usd: finiteNumber(key.limit_remaining_usd),
      requests_today: typeof key.requests_today === "number" ? key.requests_today : 50,
      requests_per_minute:
        typeof key.requests_per_minute === "number" ? key.requests_per_minute : 20,
    },
  };
}

function formatMoney(locale: Locale, value: number): string {
  return new Intl.NumberFormat(locale, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 4,
  }).format(value);
}

type FormProfile = {
  fullName: string;
  headline: string;
  roles: string;
  locations: string;
  workModes: WorkMode[];
  skills: string;
  summary: string;
  salaryMinimum: string;
  salaryMaximum: string;
  salaryCurrency: string;
  salaryPeriod: SalaryPeriod;
};

type HiddenProfile = {
  seniority: string | null;
  equity: CandidateProfile["equity"];
  dealbreakers: string[];
};

type SalaryIssue = {
  field: "minimum" | "maximum" | "currency";
  key: MessageKey;
};

const EMPTY_FORM: FormProfile = {
  fullName: "",
  headline: "",
  roles: "",
  locations: "",
  workModes: [],
  skills: "",
  summary: "",
  salaryMinimum: "",
  salaryMaximum: "",
  salaryCurrency: "USD",
  salaryPeriod: "year",
};

const EMPTY_HIDDEN: HiddenProfile = {
  seniority: null,
  equity: null,
  dealbreakers: [],
};

const MAX_PROFILE_NAME = 200;
const MAX_PROFILE_TEXT = 4000;
const MAX_PROFILE_LIST_ITEMS = 100;
const MAX_PROFILE_LIST_ITEM = 200;
const EXTRACT_DEBOUNCE_MS = 500;

function extractionInputSignature(files: File[], pasteText: string): string {
  if (files.length === 0 && pasteText.trim() === "") {
    return "";
  }
  return JSON.stringify({
    files: files.map((file) => [file.name, file.size, file.lastModified]),
    text: pasteText,
  });
}

type ProfileIssueField =
  | "fullName"
  | "headline"
  | "roles"
  | "locations"
  | "skills"
  | "summary";

type ProfileIssue = {
  field: ProfileIssueField;
  key: MessageKey;
};

function profileFieldLabelKey(loc: (string | number)[]): MessageKey {
  const [root, part] = loc;
  if (root === "salary") {
    if (part === "minimum") {
      return "onboarding.field.minimum";
    }
    if (part === "maximum") {
      return "onboarding.field.maximum";
    }
    if (part === "currency") {
      return "onboarding.field.currency";
    }
    return "onboarding.salaryHeading";
  }
  switch (root) {
    case "full_name":
      return "onboarding.field.fullName";
    case "headline":
      return "onboarding.field.headline";
    case "role_titles":
      return "onboarding.field.roles";
    case "locations":
      return "onboarding.field.locations";
    case "work_modes":
      return "onboarding.field.workModes";
    case "skills":
      return "onboarding.field.skills";
    case "summary":
      return "onboarding.field.summary";
    default:
      return "onboarding.field.profile";
  }
}

const SOURCE_LABEL_KEYS: Record<SourceName, MessageKey> = {
  greenhouse: "onboarding.source.greenhouse",
  lever: "onboarding.source.lever",
  ashby: "onboarding.source.ashby",
  remoteok: "onboarding.source.remoteok",
};

const PROVIDER_LABEL_KEYS: Record<OnboardingProvider, MessageKey> = {
  none: "onboarding.provider.none",
  ollama: "onboarding.provider.ollama",
  openai: "onboarding.provider.openai",
  anthropic: "onboarding.provider.anthropic",
  google: "onboarding.provider.google",
};

const STORED_PROVIDER_KEYS: Record<string, MessageKey> = {
  own_key: "onboarding.storedModel.provider.own_key",
  local: "onboarding.provider.ollama",
  apple_local: "settings.providerAppleLocal",
  openai_compatible: "settings.providerOpenAiCompatible",
  anthropic_compatible: "settings.providerAnthropicCompatible",
  huggingface: "onboarding.storedModel.provider.huggingface",
  cloudflare_workers_ai: "onboarding.storedModel.provider.cloudflare_workers_ai",
};

/** "Provider · model": exactly where the CV text would be sent. Never a key. */
function modelTargetLabel(locale: Locale, target: ModelTarget): string {
  const providerKey = STORED_PROVIDER_KEYS[target.provider];
  const provider = providerKey ? t(locale, providerKey) : target.provider;
  const model =
    target.model ?? (target.provider === "own_key" ? DEFAULT_OWN_KEY_MODEL : null);
  return [provider, model, target.endpoint].filter(Boolean).join(" · ");
}

const ERROR_KEYS: Record<string, MessageKey> = {
  remote_cv_consent_required: "onboarding.error.remote_cv_consent_required",
  empty_input: "onboarding.error.empty_input",
  empty: "onboarding.error.empty",
  unsupported_type: "onboarding.error.unsupported_type",
  too_large: "onboarding.error.too_large",
  too_many_files: "onboarding.error.too_many_files",
  total_too_large: "onboarding.error.total_too_large",
  text_too_large: "onboarding.error.text_too_large",
  unreadable: "onboarding.error.unreadable",
  extraction_unavailable: "onboarding.error.extraction_unavailable",
  model_disabled: "onboarding.error.model_disabled",
  model_not_configured: "onboarding.error.model_not_configured",
  model_target_unknown: "onboarding.error.model_target_unknown",
  timeout: "onboarding.error.timeout",
  mismatch: "onboarding.error.mismatch",
  extraction_failed: "onboarding.error.extraction_failed",
  invalid_name: "onboarding.error.invalid_name",
};

const ALL_SOURCES_OFF: Record<SourceName, boolean> = {
  greenhouse: false,
  lever: false,
  ashby: false,
  remoteok: false,
};

function splitList(value: string): string[] {
  const seen = new Set<string>();
  const entries: string[] = [];
  for (const raw of value.split(",")) {
    const entry = raw.trim();
    if (entry && !seen.has(entry)) {
      seen.add(entry);
      entries.push(entry);
    }
  }
  return entries;
}

function joinList(values: string[] | null | undefined): string {
  return (values ?? []).join(", ");
}

function validateProfile(form: FormProfile): ProfileIssue[] {
  const issues: ProfileIssue[] = [];
  if (form.fullName.trim().length > MAX_PROFILE_NAME) {
    issues.push({ field: "fullName", key: "onboarding.error.fullNameTooLong" });
  }
  if (form.headline.trim().length > MAX_PROFILE_NAME) {
    issues.push({ field: "headline", key: "onboarding.error.headlineTooLong" });
  }
  if (form.summary.trim().length > MAX_PROFILE_TEXT) {
    issues.push({ field: "summary", key: "onboarding.error.summaryTooLong" });
  }
  const lists: { field: ProfileIssueField; value: string }[] = [
    { field: "roles", value: form.roles },
    { field: "locations", value: form.locations },
    { field: "skills", value: form.skills },
  ];
  for (const list of lists) {
    const entries = splitList(list.value);
    if (entries.length > MAX_PROFILE_LIST_ITEMS) {
      issues.push({ field: list.field, key: "onboarding.error.listTooMany" });
    }
    if (entries.some((entry) => entry.length > MAX_PROFILE_LIST_ITEM)) {
      issues.push({ field: list.field, key: "onboarding.error.listItemTooLong" });
    }
  }
  return issues;
}

function formFromProfile(profile: CandidateProfile | null): FormProfile {
  if (!profile) {
    return { ...EMPTY_FORM, workModes: [] };
  }
  return {
    fullName: profile.full_name ?? "",
    headline: profile.headline ?? "",
    roles: joinList(profile.role_titles),
    locations: joinList(profile.locations),
    workModes: [...profile.work_modes],
    skills: joinList(profile.skills),
    summary: profile.summary ?? "",
    salaryMinimum: profile.salary ? String(profile.salary.minimum) : "",
    salaryMaximum: profile.salary?.maximum ? String(profile.salary.maximum) : "",
    salaryCurrency: profile.salary?.currency ?? "USD",
    salaryPeriod: profile.salary?.period ?? "year",
  };
}

function hiddenFromProfile(profile: CandidateProfile | null): HiddenProfile {
  if (!profile) {
    return { ...EMPTY_HIDDEN, dealbreakers: [] };
  }
  return {
    seniority: profile.seniority,
    equity: profile.equity,
    dealbreakers: [...profile.dealbreakers],
  };
}

function parseSalary(form: FormProfile): {
  salary: Salary | null;
  issues: SalaryIssue[];
} {
  const minimumText = form.salaryMinimum.trim();
  const maximumText = form.salaryMaximum.trim();
  const currency = form.salaryCurrency.trim().toUpperCase();
  const issues: SalaryIssue[] = [];
  let minimum: number | null = null;
  let maximum: number | null = null;

  if (minimumText !== "") {
    if (!/^\d+$/.test(minimumText) || Number.parseInt(minimumText, 10) <= 0) {
      issues.push({ field: "minimum", key: "onboarding.error.salaryMinimum" });
    } else {
      minimum = Number.parseInt(minimumText, 10);
    }
  }
  if (maximumText !== "") {
    if (!/^\d+$/.test(maximumText) || Number.parseInt(maximumText, 10) <= 0) {
      issues.push({ field: "maximum", key: "onboarding.error.salaryMaximum" });
    } else {
      maximum = Number.parseInt(maximumText, 10);
    }
  }
  if (
    minimumText === "" &&
    maximumText !== "" &&
    !issues.some((issue) => issue.field === "maximum")
  ) {
    issues.push({
      field: "maximum",
      key: "onboarding.error.salaryMaximumWithoutMinimum",
    });
  }
  if (minimum !== null && maximum !== null && maximum < minimum) {
    issues.push({
      field: "maximum",
      key: "onboarding.error.salaryMaximumBelowMinimum",
    });
  }
  const hasAmount = minimumText !== "" || maximumText !== "";
  if (hasAmount && !/^[A-Z]{3}$/.test(currency)) {
    issues.push({ field: "currency", key: "onboarding.error.salaryCurrency" });
  }

  if (issues.length > 0 || minimum === null) {
    return { salary: null, issues };
  }
  return {
    salary: {
      minimum,
      maximum,
      currency,
      period: form.salaryPeriod,
    },
    issues: [],
  };
}

function profileFromForm(
  form: FormProfile,
  hidden: HiddenProfile,
  salary: Salary | null,
): CandidateProfile {
  return {
    full_name: form.fullName.trim() || null,
    headline: form.headline.trim() || null,
    seniority: hidden.seniority,
    role_titles: splitList(form.roles),
    locations: splitList(form.locations),
    work_modes: [...form.workModes],
    skills: splitList(form.skills),
    summary: form.summary.trim() || null,
    salary,
    equity: hidden.equity,
    dealbreakers: [...hidden.dealbreakers],
  };
}

function profileIsEmpty(profile: CandidateProfile): boolean {
  return (
    profile.full_name === null &&
    profile.headline === null &&
    profile.seniority === null &&
    profile.role_titles.length === 0 &&
    profile.locations.length === 0 &&
    profile.work_modes.length === 0 &&
    profile.skills.length === 0 &&
    profile.summary === null &&
    profile.salary === null &&
    profile.equity === null &&
    profile.dealbreakers.length === 0
  );
}

function mergeSteps(
  first: OnboardingStep[] | undefined,
  second: OnboardingStep[] | undefined,
): OnboardingStep[] {
  const merged = new Set<OnboardingStep>([...(first ?? []), ...(second ?? [])]);
  return ONBOARDING_STEPS.filter((step) => merged.has(step));
}

function signatureOf(input: {
  form: FormProfile;
  hiddenProfile: HiddenProfile;
  profileTouched: boolean;
  sources: Record<SourceName, boolean>;
  sourcesTouched: boolean;
  provider: OnboardingProvider;
  providerTouched: boolean;
  providerExplicit: boolean;
  model: string;
}): string {
  return JSON.stringify({
    form: input.form,
    hidden: input.hiddenProfile,
    profileTouched: input.profileTouched,
    sources: input.sourcesTouched ? input.sources : null,
    providerTouched: input.providerTouched,
    provider: input.providerExplicit ? input.provider : null,
    model: input.providerExplicit ? input.model : null,
  });
}

function unresolvedOnboardingSteps(input: {
  completed: Set<string>;
  skipped: Set<string>;
  hasProfile: boolean;
  profileTouched: boolean;
  sourcesTouched: boolean;
  providerTouched: boolean;
}): OnboardingStep[] {
  return ONBOARDING_STEPS.filter((step) => {
    if (input.completed.has(step) || input.skipped.has(step)) {
      return false;
    }
    if (step === "profile") {
      return !(input.hasProfile || input.profileTouched);
    }
    if (step === "sources") {
      return !input.sourcesTouched;
    }
    return !input.providerTouched;
  });
}

function nextStepAfter(step: OnboardingStep, completed: Set<string>, skipped: Set<string>) {
  const index = ONBOARDING_STEPS.indexOf(step);
  for (let cursor = index + 1; cursor < ONBOARDING_STEPS.length; cursor += 1) {
    const candidate = ONBOARDING_STEPS[cursor];
    if (!completed.has(candidate) && !skipped.has(candidate)) {
      return candidate;
    }
  }
  return ONBOARDING_STEPS[Math.min(index + 1, ONBOARDING_STEPS.length - 1)];
}

type Snapshot = {
  form: FormProfile;
  hiddenProfile: HiddenProfile;
  profileTouched: boolean;
  sources: Record<SourceName, boolean>;
  sourcesTouched: boolean;
  provider: OnboardingProvider;
  providerTouched: boolean;
  providerExplicit: boolean;
  model: string;
  completedSteps: OnboardingStep[];
  skippedSteps: OnboardingStep[];
  status: OnboardingStatus | null;
  validationBlocked: boolean;
};

function buildCommitBody(
  snapshot: Snapshot,
  complete: boolean,
  overrideVersion?: number,
): CommitBody {
  const parsed = parseSalary(snapshot.form);
  const profile = profileFromForm(
    snapshot.form,
    snapshot.hiddenProfile,
    parsed.issues.length === 0 ? parsed.salary : null,
  );
  const hasProfileContent = !profileIsEmpty(profile);
  const shouldSendProfile =
    snapshot.profileTouched || (complete && hasProfileContent);
  const skipped = new Set(snapshot.skippedSteps);
  const includeSources = snapshot.sourcesTouched && !skipped.has("sources");
  // A completed AI step or a saved key does not constitute a legacy provider
  // override. Omit the fields so Settings remains the source of truth.
  const includeProvider = snapshot.providerExplicit;
  const completed = new Set<OnboardingStep>(snapshot.completedSteps);
  if (hasProfileContent) {
    completed.add("profile");
  }
  if (includeSources) {
    completed.add("sources");
  }
  if (snapshot.providerTouched) {
    completed.add("ai");
  }
  const body: CommitBody = {
    complete,
    completed_steps: ONBOARDING_STEPS.filter((step) => completed.has(step)),
    skipped_steps: ONBOARDING_STEPS.filter((step) => skipped.has(step)),
  };
  if (shouldSendProfile) {
    body.profile = profile;
  }
  if (includeSources) {
    body.sources = { ...snapshot.sources };
  }
  if (includeProvider) {
    body.provider = snapshot.provider;
    body.model =
      snapshot.provider === "none" ? null : snapshot.model.trim() || null;
  }
  const draftVersion = snapshot.status?.draft?.profile_version;
  const profileVersion = snapshot.status?.profile_version;
  const expected =
    overrideVersion ??
    (typeof draftVersion === "number" ? draftVersion : undefined) ??
    (typeof profileVersion === "number" ? profileVersion : undefined);
  if (expected !== undefined) {
    body.expected_profile_version = expected;
  }
  return body;
}

function errorMessageKey(code: string): MessageKey {
  return ERROR_KEYS[code] ?? "onboarding.error.generic";
}

export default function Onboarding({ locale }: { locale: Locale }) {
  const router = useRouter();
  const demoMode = useDemoMode();

  useEffect(() => {
    if (demoMode === "demo") router.replace(localePath(locale, "/jobs"));
  }, [demoMode, locale, router]);

  // This boundary also prevents draft reads, autosaves and CV extraction effects.
  if (demoMode === "regular") return <OnboardingFlow locale={locale} />;

  return (
    <AppShell locale={locale} user={null} accountStatus="loading" showPipeline={false} currentPath={localePath(locale, "/onboarding")}>
      <section className="mx-auto grid max-w-2xl gap-4 p-6">
        <h1>{t(locale, "onboarding.title")}</h1>
        <div role={demoMode === "unknown" ? "alert" : "status"} aria-busy={demoMode !== "unknown"}>
          <p>{demoMode === "unknown" ? demoCopyFor(locale, "demo.mode.unknown") : t(locale, "onboarding.loading")}</p>
          {demoMode === "unknown" ? (
            <Button onClick={() => window.location.reload()}>{t(locale, "home.retry")}</Button>
          ) : null}
        </div>
        <Link href={localePath(locale, "/jobs")}>{t(locale, "nav.jobs")}</Link>
      </section>
    </AppShell>
  );
}

function OnboardingFlow({ locale }: { locale: Locale }) {
  const router = useRouter();
  const account = useAccount();
  const experience = useExperience();
  const [experienceChoice, setExperienceChoice] = useState<"guided" | "standard" | "power">("guided");

  const [screen, setScreen] = useState<Screen>("loading");
  const [loadToken, setLoadToken] = useState(0);
  const [status, setStatus] = useState<OnboardingStatus | null>(null);
  const [activeStep, setActiveStep] = useState<OnboardingStep>("profile");
  const [profileStage, setProfileStage] = useState<"upload" | "check">("upload");
  const [form, setForm] = useState<FormProfile>({ ...EMPTY_FORM, workModes: [] });
  const [hiddenProfile, setHiddenProfile] = useState<HiddenProfile>({
    ...EMPTY_HIDDEN,
    dealbreakers: [],
  });
  const [profileTouched, setProfileTouched] = useState(false);
  const [files, setFiles] = useState<File[]>([]);
  const [pasteText, setPasteText] = useState("");
  const [clientIssues, setClientIssues] = useState<ClientFileIssue[]>([]);
  const [serverErrors, setServerErrors] = useState<OnboardingError[]>([]);
  const [apiErrors, setApiErrors] = useState<OnboardingError[]>([]);
  const [recovery, setRecovery] = useState<string[]>([]);
  const [sources, setSources] = useState<Record<SourceName, boolean>>(ALL_SOURCES_OFF);
  const [reviewBoards, setReviewBoards] = useState(false);
  const [sourcesTouched, setSourcesTouched] = useState(false);
  const [provider, setProvider] = useState<OnboardingProvider>("none");
  const [model, setModel] = useState("");
  const [providerTouched, setProviderTouched] = useState(false);
  /**
   * True only after the user picked a provider/model in this session. A
   * rehydrated label never counts: without an explicit pick, step 1 sends no
   * provider and the server uses the model stored in Settings.
   */
  const [providerExplicit, setProviderExplicit] = useState(false);
  /**
   * Non-secret view of the model stored in Settings: undefined while unread or
   * unreadable, null when nothing usable is stored.
   */
  const [storedModel, setStoredModel] = useState<StoredModel | null | undefined>(undefined);
  const [storedModelLoading, setStoredModelLoading] = useState(true);
  /** Consent is sent only with the explicit extraction that consumes it. */
  const [confirmRemoteCv, setConfirmRemoteCv] = useState(false);
  const [startKey, setStartKey] = useState("");
  const [startStatus, setStartStatus] = useState<StartStatus>({ kind: "idle" });
  const [recommendation, setRecommendation] = useState<Recommendation | null>(null);
  const [completedSteps, setCompletedSteps] = useState<OnboardingStep[]>([]);
  const [skippedSteps, setSkippedSteps] = useState<OnboardingStep[]>([]);
  const [draftState, setDraftState] = useState<DraftState>("idle");
  const [savedSignature, setSavedSignature] = useState<string | null>(null);
  const [busy, setBusy] = useState<Busy>(null);
  const [actionError, setActionError] = useState<MessageKey | null>(null);
  const [conflict, setConflict] = useState<{
    mode: "draft" | "finish";
    version: number;
  } | null>(null);
  const [settingsPending, setSettingsPending] = useState(false);
  const [pendingVersion, setPendingVersion] = useState<number | null>(null);
  const [pendingHasProfile, setPendingHasProfile] = useState(false);
  const [blockedStep, setBlockedStep] = useState<OnboardingStep | null>(null);
  const [focusNonce, setFocusNonce] = useState(0);
  const [notice, setNotice] = useState<MessageKey | null>(null);

  const lastSavedSignature = useRef<string | null>(null);
  const savingRef = useRef(false);
  const inFlightRef = useRef<Promise<boolean> | null>(null);
  const resettingRef = useRef(false);
  const terminalRef = useRef(false);
  const autosaveTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const focusStepRef = useRef<OnboardingStep | null>(null);
  const extractTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastAutoExtract = useRef<string>("");
  const extractRef = useRef<() => Promise<void>>(async () => {});
  const extractingRef = useRef(false);
  const remoteCvConsentRef = useRef(false);
  const storedModelRequestRef = useRef(0);

  const clearRemoteCvConsent = useCallback(() => {
    remoteCvConsentRef.current = false;
    setConfirmRemoteCv(false);
  }, []);

  const loadStoredModel = useCallback(async (signal?: AbortSignal) => {
    if (signal?.aborted) return;
    const request = ++storedModelRequestRef.current;
    setStoredModel(undefined);
    setStoredModelLoading(true);
    clearRemoteCvConsent();
    const next = await getStoredModel(signal);
    if (!signal?.aborted && request === storedModelRequestRef.current) {
      setStoredModel(next);
      setStoredModelLoading(false);
    }
  }, [clearRemoteCvConsent]);

  const salaryValidation = useMemo(() => parseSalary(form), [form]);
  const profileValidation = useMemo(() => validateProfile(form), [form]);
  const [serverProfileIssues, setServerProfileIssues] = useState<
    ProfileFieldError[]
  >([]);
  const validationBlocked =
    salaryValidation.issues.length > 0 ||
    profileValidation.length > 0 ||
    serverProfileIssues.length > 0;

  const latest = useRef<Snapshot>({
    form,
    hiddenProfile,
    profileTouched,
    sources,
    sourcesTouched,
    provider,
    providerTouched,
    providerExplicit,
    model,
    completedSteps,
    skippedSteps,
    status,
    validationBlocked,
  });

  useEffect(() => {
    latest.current = {
      form,
      hiddenProfile,
      profileTouched,
      sources,
      sourcesTouched,
      provider,
      providerTouched,
      providerExplicit,
      model,
      completedSteps,
      skippedSteps,
      status,
      validationBlocked,
    };
  }, [
    form,
    hiddenProfile,
    profileTouched,
    sources,
    sourcesTouched,
    provider,
    providerTouched,
    providerExplicit,
    model,
    completedSteps,
    skippedSteps,
    status,
    validationBlocked,
  ]);

  const hydrateFrom = useCallback((next: OnboardingStatus) => {
    const draft = next.draft;
    const profile = draft?.extracted ?? next.profile ?? next.sample_profile ?? null;
    if (!next.initialized) {
      setExperienceChoice("guided");
    }
    const nextForm = formFromProfile(profile);
    const nextHidden = hiddenFromProfile(profile);
    const nextSources: Record<SourceName, boolean> = {
      ...ALL_SOURCES_OFF,
      ...(next.settings?.sources ?? {}),
      ...(draft?.sources ?? {}),
    };
    const hasDraftSources = draft !== null && Object.keys(draft.sources ?? {}).length > 0;
    const nextSourcesTouched = hasDraftSources || (next.initialized && draft === null);
    const nextProvider = draft?.llm_provider ?? next.settings?.onboarding.llm_provider ?? "none";
    const nextModel = draft?.llm_model ?? next.settings?.onboarding.llm_model ?? "";
    const nextProviderTouched =
      (draft?.provider_selected ?? false) ||
      (next.settings?.onboarding.llm_provider !== null &&
        next.settings?.onboarding.llm_provider !== undefined);

    setStatus(next);
    setForm(nextForm);
    setHiddenProfile(nextHidden);
    setProfileTouched(false);
    setFiles([]);
    setPasteText(draft?.paste_text ?? "");
    lastAutoExtract.current = extractionInputSignature([], draft?.paste_text ?? "");
    setClientIssues([]);
    setServerErrors(draft?.errors ?? []);
    setApiErrors([]);
    setServerProfileIssues([]);
    setRecovery(draft?.recovery ?? next.recovery ?? []);
    setSources(nextSources);
    setSourcesTouched(nextSourcesTouched);
    setProvider(nextProvider);
    setModel(nextModel);
    setProviderTouched(nextProviderTouched);
    setProviderExplicit(false);
    clearRemoteCvConsent();
    setCompletedSteps(
      mergeSteps(
        next.settings?.onboarding.completed_steps,
        draft?.completed_steps,
      ),
    );
    setSkippedSteps(
      mergeSteps(next.settings?.onboarding.skipped_steps, draft?.skipped_steps),
    );
    setDraftState("idle");
    setActionError(null);
    setConflict(null);
    setSettingsPending(false);
    setPendingVersion(null);
    setPendingHasProfile(false);
    setBlockedStep(null);
    setNotice(null);
    setActiveStep(draft?.current_step ?? "profile");
    setProfileStage(draft?.extraction_status === "ok" ? "check" : "upload");
    setScreen(next.initialized ? "completed" : "flow");
    const signature = signatureOf({
      form: nextForm,
      hiddenProfile: nextHidden,
      profileTouched: false,
      sources: nextSources,
      sourcesTouched: nextSourcesTouched,
      provider: nextProvider,
      providerTouched: nextProviderTouched,
      providerExplicit: false,
      model: nextModel,
    });
    lastSavedSignature.current = signature;
    setSavedSignature(signature);
  }, [clearRemoteCvConsent]);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    getOnboardingStatus(controller.signal)
      .then((next) => {
        if (!cancelled) {
          hydrateFrom(next);
        }
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return;
        }
        const name = error instanceof Error ? error.name : "";
        if (name === "AbortError") {
          return;
        }
        setScreen("error");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [hydrateFrom, loadToken]);

  // Only the secret-free Settings view can establish the actual destination.
  // An unread or failed view never permits extraction.
  useEffect(() => {
    if (screen !== "flow") {
      return;
    }
    const controller = new AbortController();
    const request = ++storedModelRequestRef.current;
    void getStoredModel(controller.signal).then((next) => {
      if (!controller.signal.aborted && request === storedModelRequestRef.current) {
        setStoredModel(next);
        setStoredModelLoading(false);
      }
    });
    return () => {
      controller.abort();
    };
  }, [screen]);

  const formSignature = useMemo(
    () =>
      signatureOf({
        form,
        hiddenProfile,
        profileTouched,
        sources,
        sourcesTouched,
        provider,
        providerTouched,
        providerExplicit,
        model,
      }),
    [
      form,
      hiddenProfile,
      profileTouched,
      sources,
      sourcesTouched,
      provider,
      providerTouched,
      providerExplicit,
      model,
    ],
  );

  const flushDraft = useCallback(
    async (overrideVersion?: number): Promise<boolean> => {
      if (latest.current.validationBlocked) {
        return false;
      }
      while (true) {
        if (resettingRef.current || terminalRef.current) {
          return false;
        }
        const snapshot = latest.current;
        const signature = signatureOf(snapshot);
        if (signature === lastSavedSignature.current) {
          return true;
        }
        if (savingRef.current) {
          const current = inFlightRef.current;
          if (current === null) {
            await Promise.resolve();
            continue;
          }
          const saved = await current;
          if (!saved) {
            return false;
          }
          continue;
        }

        savingRef.current = true;
        setDraftState("saving");
        const nextOverride = overrideVersion;
        const request = (async (): Promise<boolean> => {
          try {
            const next = await commitOnboarding(
              buildCommitBody(snapshot, false, nextOverride),
            );
            const completed = mergeSteps(
              latest.current.completedSteps,
              next.draft?.completed_steps ??
                next.settings?.onboarding.completed_steps,
            );
            const skipped = mergeSteps(
              latest.current.skippedSteps,
              next.draft?.skipped_steps ??
                next.settings?.onboarding.skipped_steps,
            );
            // Response state is visible to the next queued save before any render.
            latest.current = {
              ...latest.current,
              status: next,
              completedSteps: completed,
              skippedSteps: skipped,
            };
            lastSavedSignature.current = signature;
            setSavedSignature(signature);
            setStatus(next);
            setCompletedSteps(completed);
            setSkippedSteps(skipped);
            setDraftState(
              signatureOf(latest.current) === signature ? "saved" : "saving",
            );
            setActionError(null);
            setConflict(null);
            setServerProfileIssues([]);
            return true;
          } catch (error) {
            if (error instanceof OnboardingRequestError) {
              if (error.status === 422) {
                if (error.fieldErrors.length > 0) {
                  setServerProfileIssues(error.fieldErrors);
                  setActionError(null);
                } else {
                  setActionError("onboarding.error.profileInvalid");
                }
              } else if (error.status === 409) {
                const version = conflictVersionOf(error);
                if (version !== null) {
                  setConflict({ mode: "draft", version });
                } else {
                  setActionError("onboarding.saveFailed");
                }
              } else if (error.code === "timeout") {
                setActionError("onboarding.saveTimeout");
              } else {
                setActionError("onboarding.saveFailed");
              }
            } else {
              setActionError("onboarding.saveFailed");
            }
            setDraftState("error");
            return false;
          } finally {
            savingRef.current = false;
            inFlightRef.current = null;
          }
        })();
        inFlightRef.current = request;
        const saved = await request;
        if (!saved) {
          return false;
        }
        overrideVersion = undefined;
      }
    },
    [],
  );

  useEffect(() => {
    if (
      screen !== "flow" ||
      validationBlocked ||
      resettingRef.current ||
      terminalRef.current
    ) {
      return;
    }
    if (formSignature === lastSavedSignature.current) {
      return;
    }
    const timer = setTimeout(() => {
      autosaveTimerRef.current = null;
      void flushDraft();
    }, 700);
    autosaveTimerRef.current = timer;
    return () => {
      clearTimeout(timer);
      if (autosaveTimerRef.current === timer) {
        autosaveTimerRef.current = null;
      }
    };
  }, [formSignature, screen, validationBlocked, flushDraft]);

  useEffect(() => {
    if (screen !== "flow" || focusStepRef.current !== activeStep) {
      return;
    }
    const targetId =
      activeStep === "profile"
        ? profileStage === "upload"
          ? "onboarding-step-profile"
          : "onboarding-step-check"
        : activeStep === "sources" || activeStep === "ai"
          ? "onboarding-step-connect"
          : `onboarding-step-${activeStep}`;
    const target = document.getElementById(targetId);
    focusStepRef.current = null;
    target?.focus();
  }, [activeStep, profileStage, screen, focusNonce]);

  const applyExtractionStatus = useCallback((next: OnboardingStatus) => {
    const draft = next.draft;
    const extracted = draft?.extracted ?? next.profile;
    const nextForm = extracted ? formFromProfile(extracted) : null;
    const nextHidden = hiddenFromProfile(extracted);
    const completed = mergeSteps(
      next.settings?.onboarding.completed_steps,
      draft?.completed_steps,
    );
    const skipped = mergeSteps(
      next.settings?.onboarding.skipped_steps,
      draft?.skipped_steps,
    );
    latest.current = {
      ...latest.current,
      status: next,
      completedSteps: completed,
      skippedSteps: skipped,
    };
    setStatus(next);
    if (nextForm) {
      setForm(nextForm);
      setProfileTouched(false);
    }
    setHiddenProfile(nextHidden);
    setServerErrors(draft?.errors ?? []);
    setApiErrors([]);
    setServerProfileIssues([]);
    setRecovery(draft?.recovery ?? []);
    setPasteText(draft?.paste_text ?? "");
    setCompletedSteps(completed);
    setSkippedSteps(skipped);
    if (nextForm) {
      const signature = signatureOf({
        form: nextForm,
        hiddenProfile: nextHidden,
        profileTouched: false,
        sources: latest.current.sources,
        sourcesTouched: latest.current.sourcesTouched,
        provider: latest.current.provider,
        providerTouched: latest.current.providerTouched,
        providerExplicit: latest.current.providerExplicit,
        model: latest.current.model,
      });
      lastSavedSignature.current = signature;
      setSavedSignature(signature);
    }
  }, []);

  const handleFileSelection = (event: React.ChangeEvent<HTMLInputElement>) => {
    const incoming = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (incoming.length === 0) {
      return;
    }
    const result = validateSelectedFiles(files, incoming);
    setClientIssues(result.issues);
    if (result.issues.length === 0) {
      clearRemoteCvConsent();
      setFiles(result.accepted);
    }
  };

  const checkStartKey = async () => {
    if (startStatus.kind === "checking") {
      return;
    }
    const key = startKey.trim();
    if (!key) {
      setStartStatus({ kind: "invalid" });
      return;
    }
    const previousModel = storedModel?.provider === "own_key" ? storedModel.model : null;
    ++storedModelRequestRef.current;
    setStoredModel(undefined);
    setStoredModelLoading(true);
    clearRemoteCvConsent();
    setStartStatus({ kind: "checking" });
    try {
      const saved = await fetch(`${API_BASE}/llm/settings`, {
        method: "PUT",
        cache: "no-store",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          provider: "own_key",
          api_key: key,
          model: previousModel || DEFAULT_OWN_KEY_MODEL,
        }),
      });
      if (!saved.ok) {
        setStartStatus({ kind: "error" });
        return;
      }
      const savedView = (await saved.json().catch(() => null)) as { model?: unknown } | null;
      const savedModel =
        savedView && typeof savedView.model === "string" ? savedView.model : DEFAULT_OWN_KEY_MODEL;
      setStartKey("");
      // Saving an OpenRouter key selects that actual stored connection. It
      // must not manufacture a legacy "none" or "openai" draft override.
      setProviderExplicit(false);
      setProviderTouched(true);
      latest.current = { ...latest.current, providerExplicit: false, providerTouched: true };

      let selected = savedModel;
      let rec: Recommendation | null = null;
      const answer = await fetch(`${API_BASE}/llm/recommend`, { cache: "no-store" });
      if (answer.ok) {
        rec = parseRecommendation(await answer.json().catch(() => null));
      }
      if (rec?.recommended_model && rec.recommended_model !== savedModel) {
        const applied = await fetch(`${API_BASE}/llm/settings`, {
          method: "PUT",
          cache: "no-store",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ model: rec.recommended_model }),
        });
        if (applied.ok) {
          selected = rec.recommended_model;
        }
      }
      setModel(selected);
      setRecommendation(rec);
      setStartStatus({ kind: "ready", catalog: rec !== null });
    } catch {
      setStartStatus({ kind: "error" });
    } finally {
      await loadStoredModel();
    }
  };

  // "No model" picked in this session is an explicit opt-out: nothing is sent.
  const optedOut = providerExplicit && provider === "none";
  // Legacy select labels cannot change the actual saved destination.
  const selectedTarget = !optedOut && storedModel ? storedModel : null;
  const remoteTarget: ModelTarget | null =
    selectedTarget?.remote ? selectedTarget : null;
  const autoExtractAllowed = selectedTarget !== null && !selectedTarget.remote;

  const handleExtract = async (explicit = false) => {
    if (busy !== null || extractingRef.current) {
      return;
    }
    if (extractTimerRef.current !== null) {
      clearTimeout(extractTimerRef.current);
      extractTimerRef.current = null;
    }
    const consentForRequest = explicit && remoteTarget !== null && remoteCvConsentRef.current;
    // Consume before validation, file encoding, or any await. Neither a second
    // click nor a later navigation/debounce can reuse this acknowledgement.
    if (explicit) {
      clearRemoteCvConsent();
    }
    if (optedOut) {
      if (explicit) setActionError("onboarding.error.model_disabled");
      return;
    }
    if (storedModel === undefined) {
      if (explicit) setActionError("onboarding.error.model_target_unknown");
      return;
    }
    if (storedModel === null) {
      if (explicit) setActionError("onboarding.error.model_not_configured");
      return;
    }
    if (remoteTarget !== null && !consentForRequest) {
      // Only the explicit Read CV action can send a remote request.
      setActionError("onboarding.error.remote_cv_consent_required");
      return;
    }
    if (!explicit && !autoExtractAllowed) {
      return;
    }
    lastAutoExtract.current = extractionInputSignature(files, pasteText);
    extractingRef.current = true;
    setBusy("extract");
    setActionError(null);
    setClientIssues([]);
    setApiErrors([]);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 125_000);
    try {
      const encoded = await Promise.all(
        files.map(async (file) => ({
          name: file.name,
          content_base64: await fileToBase64(file),
        })),
      );
      const next = await extractOnboarding(
        {
          ...(encoded.length > 0 ? { files: encoded } : {}),
          ...(pasteText.trim() ? { text: pasteText } : {}),
          // Only a provider the user picked in this session is sent. Without
          // one the server reads the model stored in Settings; a rehydrated
          // "none" label must never opt out on the user's behalf.
          ...(providerExplicit
            ? { provider, model: model.trim() || null }
            : {}),
          ...(consentForRequest ? { confirm_remote_cv: true as const } : {}),
        },
        controller.signal,
      );
      applyExtractionStatus(next);
      if (next.draft?.extraction_status === "ok") {
        setFiles([]);
        lastAutoExtract.current = extractionInputSignature(
          [],
          next.draft?.paste_text ?? "",
        );
        focusStepRef.current = "profile";
        setProfileStage("check");
        setFocusNonce((value) => value + 1);
      }
    } catch (error) {
      if (error instanceof Error && error.name === "AbortError") {
        setActionError("onboarding.error.timeout");
      } else if (error instanceof OnboardingRequestError) {
        if (error.errors.length > 0) {
          setApiErrors(error.errors);
        } else if (error.code !== null && ERROR_KEYS[error.code] !== undefined) {
          setActionError(ERROR_KEYS[error.code]);
        } else {
          setActionError("onboarding.error.generic");
        }
      } else {
        setActionError("onboarding.error.generic");
      }
    } finally {
      clearTimeout(timer);
      extractingRef.current = false;
      setBusy(null);
    }
  };

  useEffect(() => {
    extractRef.current = () => handleExtract(false);
  });

  const extractionInput = useMemo(
    () => extractionInputSignature(files, pasteText),
    [files, pasteText],
  );

  useEffect(() => {
    if (screen !== "flow" || activeStep !== "profile" || profileStage !== "upload") {
      return;
    }
    if (extractionInput === "" || extractionInput === lastAutoExtract.current) {
      return;
    }
    if (busy !== null) {
      return;
    }
    if (!autoExtractAllowed) {
      // A remote or unknown target: the text leaves this device only on an
      // explicit "Read my CV" press with consent.
      return;
    }
    const timer = setTimeout(() => {
      extractTimerRef.current = null;
      void extractRef.current();
    }, EXTRACT_DEBOUNCE_MS);
    extractTimerRef.current = timer;
    return () => {
      clearTimeout(timer);
      if (extractTimerRef.current === timer) {
        extractTimerRef.current = null;
      }
    };
  }, [extractionInput, screen, activeStep, profileStage, busy, autoExtractAllowed]);

  const ensureSaved = async (): Promise<boolean> => {
    // Navigation only saves already-entered profile fields. Reading a CV is
    // a separate action and must never be initiated by Continue or Skip.
    clearRemoteCvConsent();
    if (extractTimerRef.current !== null) {
      clearTimeout(extractTimerRef.current);
      extractTimerRef.current = null;
    }
    if (validationBlocked || latest.current.validationBlocked) {
      setActionError("onboarding.saveBlocked");
      setActiveStep("profile");
      setProfileStage("check");
      focusStepRef.current = "profile";
      setFocusNonce((value) => value + 1);
      return false;
    }
    if (!(await flushDraft())) {
      return false;
    }
    setActionError(null);
    return true;
  };

  const handleContinue = async () => {
    clearRemoteCvConsent();
    if (activeStep === "profile") {
      if (profileStage === "upload") {
        focusStepRef.current = "profile";
        setProfileStage("check");
        setFocusNonce((value) => value + 1);
        return;
      }
      if (!(await ensureSaved())) {
        return;
      }
      setSourcesTouched(true);
      latest.current = { ...latest.current, sourcesTouched: true };
      focusStepRef.current = "sources";
      setActiveStep("sources");
      setFocusNonce((value) => value + 1);
    }
  };

  const handleBack = async () => {
    clearRemoteCvConsent();
    if (activeStep === "profile") {
      if (profileStage === "check") {
        focusStepRef.current = "profile";
        setProfileStage("upload");
        setFocusNonce((value) => value + 1);
      }
      return;
    }
    if (!(await ensureSaved())) {
      return;
    }
    focusStepRef.current = "profile";
    setActiveStep("profile");
    setProfileStage("check");
    setFocusNonce((value) => value + 1);
  };

  const handleSkip = async (step: OnboardingStep) => {
    if (busy !== null) {
      return;
    }
    setBusy("skip");
    setActionError(null);
    try {
      if (!(await ensureSaved())) {
        return;
      }
      const next = await skipOnboarding([step]);
      setStatus(next);
      const nextCompleted = mergeSteps(
        completedSteps,
        next.draft?.completed_steps ?? next.settings?.onboarding.completed_steps,
      );
      const nextSkipped = mergeSteps(
        skippedSteps,
        next.draft?.skipped_steps ?? next.settings?.onboarding.skipped_steps,
      );
      setCompletedSteps(nextCompleted);
      setSkippedSteps(nextSkipped);
      setNotice("onboarding.stepSkipped");
      if (next.initialized) {
        router.replace(localePath(locale, "/"));
        return;
      }
      const target = nextStepAfter(
        step,
        new Set(nextCompleted),
        new Set(nextSkipped),
      );
      focusStepRef.current = target;
      setActiveStep(target);
      setFocusNonce((value) => value + 1);
    } catch {
      setActionError("onboarding.skipError");
    } finally {
      setBusy(null);
    }
  };

  const handleSkipAll = async () => {
    if (busy !== null) {
      return;
    }
    clearRemoteCvConsent();
    setBusy("skipAll");
    setActionError(null);
    terminalRef.current = true;
    if (autosaveTimerRef.current !== null) {
      clearTimeout(autosaveTimerRef.current);
      autosaveTimerRef.current = null;
    }
    try {
      if (inFlightRef.current !== null) {
        await inFlightRef.current;
      }
      const next = await skipOnboarding([...ONBOARDING_STEPS]);
      setStatus(next);
      router.replace(localePath(locale, "/"));
    } catch {
      setActionError("onboarding.skipError");
    } finally {
      terminalRef.current = false;
      setBusy(null);
    }
  };

  const applyPendingVersion = (version: number) => {
    const current = latest.current.status;
    if (current === null) {
      return;
    }
    const next: OnboardingStatus = {
      ...current,
      profile_version: version,
      draft: current.draft
        ? { ...current.draft, profile_version: version }
        : current.draft,
    };
    latest.current = { ...latest.current, status: next };
    setStatus(next);
  };

  const finish = async (overrideVersion?: number) => {
    if (busy !== null) {
      return;
    }
    clearRemoteCvConsent();
    if (validationBlocked) {
      setActionError("onboarding.saveBlocked");
      setActiveStep("profile");
      setProfileStage("check");
      focusStepRef.current = "profile";
      setFocusNonce((value) => value + 1);
      return;
    }
    if (!sourcesTouched) {
      setSourcesTouched(true);
      latest.current = { ...latest.current, sourcesTouched: true };
    }
    const candidate = profileFromForm(
      form,
      hiddenProfile,
      salaryValidation.salary,
    );
    const modelChoiceReady = providerTouched || storedModel != null;
    if (modelChoiceReady && !providerTouched) {
      setProviderTouched(true);
      latest.current = { ...latest.current, providerTouched: true };
    }
    const unresolved = unresolvedOnboardingSteps({
      completed: new Set(completedSteps),
      skipped: new Set(skippedSteps),
      hasProfile: !profileIsEmpty(candidate),
      profileTouched,
      sourcesTouched: true,
      providerTouched: modelChoiceReady,
    });
    if (unresolved.length > 0) {
      const first = unresolved[0];
      setBlockedStep(first);
      setActionError(null);
      setActiveStep(first);
      if (first === "profile") {
        setProfileStage("check");
      }
      focusStepRef.current = first;
      setFocusNonce((value) => value + 1);
      return;
    }
    setBlockedStep(null);
    setBusy("finish");
    setActionError(null);
    setConflict(null);
    setSettingsPending(false);
    terminalRef.current = true;
    if (autosaveTimerRef.current !== null) {
      clearTimeout(autosaveTimerRef.current);
      autosaveTimerRef.current = null;
    }
    try {
      if (inFlightRef.current !== null) {
        await inFlightRef.current;
      }
      const snapshot = latest.current;
      await commitOnboarding(buildCommitBody(snapshot, true, overrideVersion));
      router.replace(localePath(locale, reviewBoards ? "/settings?tab=sources" : "/"));
    } catch (error) {
      if (error instanceof OnboardingRequestError) {
        if (error.status === 422) {
          if (error.fieldErrors.length > 0) {
            setServerProfileIssues(error.fieldErrors);
            setActionError(null);
            setActiveStep("profile");
            setProfileStage("check");
            focusStepRef.current = "profile";
            setFocusNonce((value) => value + 1);
          } else {
            setActionError("onboarding.error.profileInvalid");
          }
        } else if (error.status === 409) {
          const version = conflictVersionOf(error);
          if (version !== null) {
            setConflict({ mode: "finish", version });
            setActiveStep("profile");
            setProfileStage("check");
            focusStepRef.current = "profile";
            setFocusNonce((value) => value + 1);
          } else {
            setActionError("onboarding.commitError");
          }
        } else if (error.status === 503 && error.code === "onboarding_settings_pending") {
          const version = pendingVersionOf(error);
          setSettingsPending(true);
          setPendingVersion(version);
          setPendingHasProfile(version !== null);
          if (version !== null) {
            applyPendingVersion(version);
          }
        } else if (error.code === "timeout") {
          setActionError("onboarding.commitTimeout");
        } else {
          setActionError("onboarding.commitError");
        }
      } else {
        setActionError("onboarding.commitError");
      }
    } finally {
      terminalRef.current = false;
      setBusy(null);
    }
  };

  const rebaseConflict = async () => {
    if (conflict === null || busy !== null) {
      return;
    }
    if (conflict.mode === "draft") {
      setBusy("rebase");
      const version = conflict.version;
      try {
        setConflict(null);
        if (await flushDraft(version)) {
          setActionError(null);
        }
      } finally {
        setBusy(null);
      }
      return;
    }
    await finish(conflict.version);
  };

  const handleReset = async () => {
    if (busy !== null) {
      return;
    }
    clearRemoteCvConsent();
    resettingRef.current = true;
    if (autosaveTimerRef.current !== null) {
      clearTimeout(autosaveTimerRef.current);
      autosaveTimerRef.current = null;
    }
    setBusy("reset");
    setActionError(null);
    try {
      const current = inFlightRef.current;
      if (current !== null) {
        await current;
      }
      const next = await resetOnboarding();
      setReviewBoards(false);
      const nextSources = { ...ALL_SOURCES_OFF, ...(next.settings?.sources ?? {}) };
      const nextProvider = next.settings?.onboarding.llm_provider ?? "none";
      const nextModel = next.settings?.onboarding.llm_model ?? "";
      const nextForm = { ...EMPTY_FORM, workModes: [] };
      const nextHidden = { ...EMPTY_HIDDEN, dealbreakers: [] };
      const signature = signatureOf({
        form: nextForm,
        hiddenProfile: nextHidden,
        profileTouched: false,
        sources: nextSources,
        sourcesTouched: false,
        provider: nextProvider,
        providerTouched: false,
        providerExplicit: false,
        model: nextModel,
      });
      latest.current = {
        form: nextForm,
        hiddenProfile: nextHidden,
        profileTouched: false,
        sources: nextSources,
        sourcesTouched: false,
        provider: nextProvider,
        providerTouched: false,
        providerExplicit: false,
        model: nextModel,
        completedSteps: [],
        skippedSteps: [],
        status: next,
        validationBlocked: false,
      };
      lastSavedSignature.current = signature;
      setSavedSignature(signature);
      setStatus(next);
      setForm(nextForm);
      setHiddenProfile(nextHidden);
      setProfileTouched(false);
      setFiles([]);
      setPasteText("");
      lastAutoExtract.current = "";
      if (extractTimerRef.current !== null) {
        clearTimeout(extractTimerRef.current);
        extractTimerRef.current = null;
      }
      setClientIssues([]);
      setServerErrors([]);
      setApiErrors([]);
      setServerProfileIssues([]);
      setRecovery([]);
      setSources(nextSources);
      setSourcesTouched(false);
      setProvider(nextProvider);
      setModel(nextModel);
      setProviderTouched(false);
      setProviderExplicit(false);
      clearRemoteCvConsent();
      setCompletedSteps([]);
      setSkippedSteps([]);
      setActiveStep("profile");
      setProfileStage("upload");
      setDraftState("idle");
      setConflict(null);
      setSettingsPending(false);
      setPendingVersion(null);
      setPendingHasProfile(false);
      setBlockedStep(null);
      setNotice("onboarding.resetDone");
    } catch {
      setActionError("onboarding.resetError");
    } finally {
      resettingRef.current = false;
      setBusy(null);
    }
  };

  const handleEdit = () => {
    clearRemoteCvConsent();
    setStoredModel(undefined);
    setStoredModelLoading(true);
    const nextSourcesTouched = true;
    const nextProviderTouched = true;
    setSourcesTouched(nextSourcesTouched);
    setProviderTouched(nextProviderTouched);
    setProfileTouched(false);
    const signature = signatureOf({
      form,
      hiddenProfile,
      profileTouched: false,
      sources,
      sourcesTouched: nextSourcesTouched,
      provider,
      providerTouched: nextProviderTouched,
      providerExplicit,
      model,
    });
    lastSavedSignature.current = signature;
    setSavedSignature(signature);
    setActiveStep("profile");
    setProfileStage("check");
    setScreen("flow");
  };

  const updateForm = (patch: Partial<FormProfile>) => {
    setProfileTouched(true);
    setServerProfileIssues([]);
    setForm((current) => ({ ...current, ...patch }));
  };

  const toggleWorkMode = (mode: WorkMode) => {
    setProfileTouched(true);
    setServerProfileIssues([]);
    setForm((current) => ({
      ...current,
      workModes: current.workModes.includes(mode)
        ? current.workModes.filter((entry) => entry !== mode)
        : [...current.workModes, mode],
    }));
  };

  const completedSet = new Set<string>(completedSteps);
  const skippedSet = new Set<string>(skippedSteps);
  const profileNow = profileFromForm(form, hiddenProfile, salaryValidation.salary);
  const unresolvedNow = unresolvedOnboardingSteps({
    completed: completedSet,
    skipped: skippedSet,
    hasProfile: !profileIsEmpty(profileNow),
    profileTouched,
    sourcesTouched,
    providerTouched,
  });
  const currentSignatureSaved =
    savedSignature !== null && savedSignature === formSignature;
  const truthfulness: DraftState = validationBlocked
    ? "blocked"
    : draftState === "saved" && !currentSignatureSaved
      ? "saving"
      : draftState;
  const draftStatusText =
    truthfulness === "blocked"
      ? t(locale, "onboarding.save.blocked")
      : truthfulness === "saving"
        ? t(locale, "onboarding.save.saving")
        : truthfulness === "saved"
          ? t(locale, "onboarding.save.saved")
          : truthfulness === "error"
            ? t(locale, "onboarding.save.error")
            : t(locale, "onboarding.draftLabel");
  const draftDataState = truthfulness;
  const editingInitialized = screen === "flow" && status?.initialized === true;
  const minimumIssue = salaryValidation.issues.find(
    (issue) => issue.field === "minimum",
  );
  const maximumIssue = salaryValidation.issues.find(
    (issue) => issue.field === "maximum",
  );
  const currencyIssue = salaryValidation.issues.find(
    (issue) => issue.field === "currency",
  );
  const profileIssueFor = (field: ProfileIssueField) =>
    profileValidation.find((issue) => issue.field === field);
  const serverIssueLabels = Array.from(
    new Set(serverProfileIssues.map((error) => profileFieldLabelKey(error.loc))),
  );
  const extractionStatus = status?.draft?.extraction_status ?? "none";
  const extractionOk = extractionStatus === "ok";
  const extractionWarnings = extractionOk ? serverErrors : [];
  const recoveryVisible =
    !extractionOk && (extractionStatus === "recovery" || recovery.length > 0);

  const connectStep = activeStep === "sources" || activeStep === "ai";
  const flowPosition: 1 | 2 | 3 =
    activeStep === "profile" ? (profileStage === "upload" ? 1 : 2) : 3;
  const reviewMode = extractionOk && !profileIsEmpty(profileNow);

  const profileTextField = (
    field: "fullName" | "headline" | "roles" | "locations" | "skills",
    labelKey: MessageKey,
    hintKey?: MessageKey,
  ) => {
    const issue = profileIssueFor(field);
    const hintId = `${field}-hint`;
    const errorId = `profile-error-${field}`;
    const describedBy =
      [hintKey ? hintId : null, issue ? errorId : null].filter(Boolean).join(" ") ||
      undefined;
    return (
      <label className="onboarding-field">
        <span>{t(locale, labelKey)}</span>
        <Input
          className="onboarding-input"
          value={form[field]}
          aria-invalid={issue ? true : undefined}
          aria-describedby={describedBy}
          onChange={(event) =>
            updateForm({ [field]: event.target.value } as Partial<FormProfile>)
          }
        />
        {hintKey ? (
          <span className="onboarding-hint" id={hintId}>
            {t(locale, hintKey)}
          </span>
        ) : null}
        {issue ? (
          <span
            className="onboarding-hint onboarding-field-error"
            id={errorId}
            data-testid={errorId}
            role="alert"
          >
            {t(
              locale,
              issue.key,
              field === "roles" || field === "locations" || field === "skills"
                ? { field: t(locale, labelKey) }
                : {},
            )}
          </span>
        ) : null}
      </label>
    );
  };

  const summaryField = () => {
    const issue = profileIssueFor("summary");
    return (
      <label className="onboarding-field">
        <span>{t(locale, "onboarding.field.summary")}</span>
        <Textarea
          className="onboarding-textarea"
          value={form.summary}
          aria-invalid={issue ? true : undefined}
          aria-describedby={issue ? "profile-error-summary" : undefined}
          onChange={(event) => updateForm({ summary: event.target.value })}
        />
        {issue ? (
          <span
            className="onboarding-hint onboarding-field-error"
            id="profile-error-summary"
            data-testid="profile-error-summary"
            role="alert"
          >
            {t(locale, issue.key)}
          </span>
        ) : null}
      </label>
    );
  };

  const workModesField = () => (
    <fieldset className="onboarding-fieldset">
      <legend>{t(locale, "onboarding.field.workModes")}</legend>
      <div className="onboarding-checkboxes">
        {(["remote", "hybrid", "onsite"] as WorkMode[]).map((mode) => (
          <label key={mode} className="onboarding-checkbox">
            <input
              type="checkbox"
              checked={form.workModes.includes(mode)}
              onChange={() => toggleWorkMode(mode)}
            />
            <span>{t(locale, `onboarding.mode.${mode}` as MessageKey)}</span>
          </label>
        ))}
      </div>
    </fieldset>
  );

  const salaryFields = () => (
    <fieldset className="onboarding-fieldset">
      <legend>{t(locale, "onboarding.salaryHeading")}</legend>
      <div className="onboarding-grid">
        <div className="onboarding-field">
          <label htmlFor="salary-minimum">{t(locale, "onboarding.field.minimum")}</label>
          <Input
            id="salary-minimum"
            className="onboarding-input"
            inputMode="numeric"
            value={form.salaryMinimum}
            aria-invalid={minimumIssue ? true : undefined}
            aria-describedby={minimumIssue ? "salary-minimum-error" : undefined}
            onChange={(event) => updateForm({ salaryMinimum: event.target.value })}
          />
          {minimumIssue ? (
            <span
              className="onboarding-hint onboarding-field-error"
              id="salary-minimum-error"
              data-testid="salary-error-minimum"
              role="alert"
            >
              {t(locale, minimumIssue.key)}
            </span>
          ) : null}
        </div>
        <div className="onboarding-field">
          <label htmlFor="salary-maximum">{t(locale, "onboarding.field.maximum")}</label>
          <Input
            id="salary-maximum"
            className="onboarding-input"
            inputMode="numeric"
            value={form.salaryMaximum}
            aria-invalid={maximumIssue ? true : undefined}
            aria-describedby={maximumIssue ? "salary-maximum-error" : undefined}
            onChange={(event) => updateForm({ salaryMaximum: event.target.value })}
          />
          {maximumIssue ? (
            <span
              className="onboarding-hint onboarding-field-error"
              id="salary-maximum-error"
              data-testid="salary-error-maximum"
              role="alert"
            >
              {t(locale, maximumIssue.key)}
            </span>
          ) : null}
        </div>
        <div className="onboarding-field">
          <label htmlFor="salary-currency">{t(locale, "onboarding.field.currency")}</label>
          <Input
            id="salary-currency"
            className="onboarding-input"
            maxLength={3}
            value={form.salaryCurrency}
            aria-invalid={currencyIssue ? true : undefined}
            aria-describedby={currencyIssue ? "salary-currency-error" : undefined}
            onChange={(event) =>
              updateForm({ salaryCurrency: event.target.value.toUpperCase() })
            }
          />
          {currencyIssue ? (
            <span
              className="onboarding-hint onboarding-field-error"
              id="salary-currency-error"
              data-testid="salary-error-currency"
              role="alert"
            >
              {t(locale, currencyIssue.key)}
            </span>
          ) : null}
        </div>
        <div className="onboarding-field">
          <label htmlFor="salary-period">{t(locale, "onboarding.field.period")}</label>
          <NativeSelect
            id="salary-period"
            className="control onboarding-input"
            value={form.salaryPeriod}
            onChange={(event) =>
              updateForm({ salaryPeriod: event.target.value as SalaryPeriod })
            }
          >
            {(["year", "month", "hour"] as SalaryPeriod[]).map((period) => (
              <option key={period} value={period}>
                {t(locale, `onboarding.period.${period}` as MessageKey)}
              </option>
            ))}
          </NativeSelect>
        </div>
      </div>
      <p className="onboarding-hint">{t(locale, "onboarding.salaryHint")}</p>
    </fieldset>
  );

  const fullProfileForm = (
    <section
      className="shell-panel onboarding-panel onboarding-review"
      aria-labelledby="review-heading"
    >
      <h2 id="review-heading">{t(locale, "onboarding.reviewHeading")}</h2>
      <p className="shell-lede">{t(locale, "onboarding.reviewLede")}</p>

      <div className="onboarding-grid">
        {profileTextField("fullName", "onboarding.field.fullName")}
        {profileTextField("headline", "onboarding.field.headline")}
        {profileTextField("roles", "onboarding.field.roles", "onboarding.field.rolesHint")}
        {profileTextField(
          "locations",
          "onboarding.field.locations",
          "onboarding.field.locationsHint",
        )}
      </div>

      {workModesField()}
      {profileTextField("skills", "onboarding.field.skills", "onboarding.field.skillsHint")}
      {summaryField()}
      {salaryFields()}
    </section>
  );

  const salaryPeriodLabel = t(
    locale,
    `onboarding.period.${form.salaryPeriod}` as MessageKey,
  );
  const salaryDisplay =
    form.salaryMinimum.trim() === "" && form.salaryMaximum.trim() === ""
      ? ""
      : form.salaryMaximum.trim() === ""
        ? tw(locale, "wave3.salaryFrom", {
            currency: form.salaryCurrency,
            minimum: form.salaryMinimum,
            period: salaryPeriodLabel,
          })
        : tw(locale, "wave3.salaryRange", {
            currency: form.salaryCurrency,
            minimum: form.salaryMinimum,
            maximum: form.salaryMaximum,
            period: salaryPeriodLabel,
          });
  const workModeLabels = form.workModes
    .map((mode) => t(locale, `onboarding.mode.${mode}` as MessageKey))
    .join(", ");

  const reviewCard = (
    id: string,
    title: string,
    value: string,
    body: React.ReactNode,
  ) => {
    return (
      <section
        key={id}
        className="shell-panel onboarding-panel"
        data-testid={`review-card-${id}`}
      >
        <div className="flex items-start justify-between gap-3">
          <div>
            <h3>{title}</h3>
            {value.trim() === "" ? null : (
              <p className="onboarding-hint">{value}</p>
            )}
          </div>
        </div>
        <div id={`review-edit-${id}`} className="mt-3 space-y-3">
          {body}
        </div>
      </section>
    );
  };

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, "/onboarding")}
    >
      {screen === "loading" ? (
        <section className="shell-page onboarding-page" aria-busy="true">
          <h1>{t(locale, "onboarding.title")}</h1>
          <p className="shell-lede" role="status">
            {t(locale, "onboarding.loading")}
          </p>
        </section>
      ) : null}

      {screen === "error" ? (
        <section className="shell-page onboarding-page">
          <h1>{t(locale, "onboarding.title")}</h1>
          <div className="shell-panel error" data-testid="onboarding-load-error">
            <h2>{t(locale, "onboarding.loadErrorHeading")}</h2>
            <p>{t(locale, "onboarding.loadErrorBody")}</p>
            <Button
              type="button"
              variant="outline"
              className="min-h-11 min-w-11 whitespace-normal"
              onClick={() => {
                setScreen("loading");
                setLoadToken((value) => value + 1);
              }}
            >
              {t(locale, "onboarding.retry")}
            </Button>
          </div>
        </section>
      ) : null}

      {screen === "completed" ? (
        <section className="shell-page onboarding-page">
          <h1>{t(locale, "onboarding.completed.title")}</h1>
          <p className="shell-lede">{t(locale, "onboarding.completed.body")}</p>
          {status?.sample_data ? (
            <p className="shell-panel onboarding-sample-note" data-testid="sample-profile-note">
              {t(locale, "onboarding.completed.sample")}
            </p>
          ) : null}
          <div className="onboarding-actions">
            <Button asChild className="min-h-11 min-w-11 whitespace-normal">
              <Link href={localePath(locale, "/")}>
                {t(locale, "onboarding.completed.today")}
              </Link>
            </Button>
            <Button type="button" variant="outline" className="min-h-11 min-w-11 whitespace-normal" onClick={handleEdit}>
              {t(locale, "onboarding.completed.edit")}
            </Button>
          </div>
        </section>
      ) : null}

      {screen === "flow" ? (
        <section className="shell-page onboarding-page" aria-labelledby="onboarding-heading">
          <header className="onboarding-head">
            <p className="onboarding-eyebrow">{t(locale, "onboarding.eyebrow")}</p>
            <h1 id="onboarding-heading">{t(locale, "onboarding.title")}</h1>
            <p className="shell-lede">{t(locale, "onboarding.lede")}</p>
            {!status?.initialized ? (
              <section data-testid="onboarding-experience" className="grid gap-2">
                {/* This file is a standalone browser application outside the Next router. */}
                {/* eslint-disable-next-line @next/next/no-html-link-for-pages */}
                <a className="inline-flex min-h-11 items-center underline" lang="en" href="/find/">
                  Find real openings in English without setting up AI
                </a>
                <h2>{experienceCopy(locale, "experience.onboarding.title")}</h2>
                <p className="shell-lede">{experienceCopy(locale, "experience.onboarding.lede")}</p>
                <ExperienceSwitch value={experienceChoice} onChange={(mode) => { setExperienceChoice(mode); void experience.setExperienceMode(mode); }} locale={locale} />
                <p className="onboarding-hint">{experienceCopy(locale, "experience.newcomerDefaultNote")}</p>
              </section>
            ) : null}
            {experience.isError ? (
              <p role="alert" className="shell-panel error">
                {experienceCopy(locale, "experience.sync.error")}
              </p>
            ) : null}
          </header>

          <nav aria-label={t(locale, "onboarding.progressLabel")}>
            <ol className="onboarding-track" data-testid="onboarding-progress">
              {([1, 2, 3] as const).map((step) => (
                <li key={step} aria-current={flowPosition === step ? "step" : undefined} data-state={flowPosition === step ? "current" : flowPosition > step ? "past" : "next"}>
                  <span>{step}</span>
                  {tw(locale, `wave3.step.${step}`)}
                </li>
              ))}
            </ol>
            <p className="sr-only" role="status">
              {tw(locale, "wave3.stepOf", { current: flowPosition })}
              {" — "}
              {tw(locale, `wave3.step.${flowPosition}`)}
            </p>
          </nav>

          <div className="onboarding-status-row">
            <p className="onboarding-draft-label">
              {draftStatusText !== t(locale, "onboarding.draftLabel") ? `${t(locale, "onboarding.draftLabel")}: ` : null}
              <span
                data-testid="draft-status"
                role="status"
                aria-live="polite"
                data-state={draftDataState}
              >
                {draftStatusText}
              </span>
            </p>
            <Button
              type="button"
              variant="outline"
              className="min-h-11 min-w-11 whitespace-normal"
              onClick={handleReset}
              aria-busy={busy === "reset" ? "true" : undefined}
              disabled={busy !== null}
            >
              {t(locale, "onboarding.reset")}
            </Button>
          </div>
          <p className="onboarding-hint">{t(locale, "onboarding.resetNote")}</p>

          {notice ? (
            <p className="shell-panel success" role="status">
              {t(locale, notice)}
            </p>
          ) : null}

          {blockedStep !== null && unresolvedNow.includes(blockedStep) ? (
            <p className="shell-panel error" data-testid="finish-blocked" role="alert">
              {t(locale, "onboarding.finishUnresolved", {
                step: t(locale, `onboarding.step.${blockedStep}` as MessageKey),
              })}
            </p>
          ) : null}

          {actionError ? (
            <div className="shell-panel error" role="alert">
              <p>{t(locale, actionError)}</p>
              {(actionError === "onboarding.saveFailed" ||
                actionError === "onboarding.saveTimeout") &&
              draftState === "error" &&
              conflict === null &&
              !validationBlocked ? (
                <Button
                  type="button"
                  variant="outline"
                  className="min-h-11 min-w-11 whitespace-normal"
                  data-testid="draft-retry"
                  onClick={() => void flushDraft()}
                  disabled={busy !== null}
                >
                  {t(locale, "onboarding.retryDraft")}
                </Button>
              ) : null}
            </div>
          ) : null}

          {serverProfileIssues.length > 0 ? (
            <div
              className="shell-panel error"
              data-testid="profile-field-errors"
              role="alert"
            >
              <ul className="onboarding-errors">
                {serverIssueLabels.map((labelKey) => (
                  <li key={labelKey}>
                    {t(locale, "onboarding.error.profileField", {
                      field: t(locale, labelKey),
                    })}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {conflict !== null ? (
            <div
              className="shell-panel error"
              data-testid="onboarding-conflict"
              data-mode={conflict.mode}
              role="alert"
            >
              <h2>{t(locale, "onboarding.conflictHeading")}</h2>
              <p>{t(locale, "onboarding.conflictBody", { version: conflict.version })}</p>
              <Button
                type="button"
                variant="outline"
                className="min-h-11 min-w-11 whitespace-normal"
                onClick={() => void rebaseConflict()}
                disabled={busy !== null}
              >
                {t(
                  locale,
                  conflict.mode === "draft"
                    ? "onboarding.conflictDraftRebase"
                    : "onboarding.conflictRebase",
                  { version: conflict.version },
                )}
              </Button>
            </div>
          ) : null}

          {settingsPending ? (
            <div className="shell-panel error" data-testid="onboarding-pending" role="alert">
              <p>
                {t(
                  locale,
                  pendingHasProfile
                    ? "onboarding.settingsPendingProfile"
                    : "onboarding.settingsPendingNoProfile",
                )}
              </p>
              <Button
                type="button"
                variant="outline"
                className="min-h-11 min-w-11 whitespace-normal"
                onClick={() => void finish(pendingVersion ?? undefined)}
                disabled={busy !== null}
              >
                {t(locale, "onboarding.retrySave")}
              </Button>
            </div>
          ) : null}

          {activeStep === "profile" && extractionWarnings.length > 0 ? (
            <div
              className="shell-panel success onboarding-recovery"
              data-testid="extraction-warnings"
              role="status"
            >
              <h2>{t(locale, "onboarding.extractionWarningsHeading")}</h2>
              <p>{t(locale, "onboarding.extractionWarningsBody")}</p>
              <ul className="onboarding-errors">
                {extractionWarnings.map((error, index) => (
                  <li key={`${error.code}-${error.file ?? ""}-${index}`}>
                    {error.file
                      ? t(locale, "onboarding.errorWithFile", {
                          file: error.file,
                          message: t(locale, errorMessageKey(error.code)),
                        })
                      : t(locale, errorMessageKey(error.code))}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {activeStep === "profile" && profileStage === "upload" ? (
            <div
              className="onboarding-step"
              data-testid="onboarding-step-profile"
              id="onboarding-step-profile"
              tabIndex={-1}
            >
              <section
                className="shell-panel onboarding-panel onboarding-drop"
                aria-labelledby="cv-heading"
              >
                <h2 id="cv-heading">{tw(locale, "wave3.uploadTitle")}</h2>
                <p className="shell-lede">{tw(locale, "wave3.uploadLede")}</p>
                <label className="onboarding-field">
                  <span className="onboarding-file-picker" data-testid="file-picker">
                    <input
                      type="file"
                      className="onboarding-file-input"
                      multiple
                      accept={SUPPORTED_EXTENSIONS.join(",")}
                      onChange={handleFileSelection}
                      aria-label={t(locale, "onboarding.filesLabel")}
                      aria-describedby="cv-files-hint"
                    />
                    <span className="onboarding-file-picker-face" aria-hidden="true">
                      <FileUp className="mx-auto mb-2 size-6" aria-hidden />
                      {t(locale, "onboarding.dropLabel")}
                      <span className="onboarding-file-picker-sub">
                        {t(locale, "onboarding.dropHint")}
                      </span>
                    </span>
                  </span>
                </label>
                <p className="onboarding-hint" id="cv-files-hint">
                  {t(locale, "onboarding.filesHint")}
                </p>
                {files.length > 0 ? (
                  <div>
                    <p className="onboarding-hint">{t(locale, "onboarding.filesSelected")}</p>
                    <ul className="onboarding-file-list">
                      {files.map((file) => (
                        <li key={file.name}>
                          <span>
                            {t(locale, "onboarding.fileSize", {
                              name: file.name,
                              size: Math.ceil(file.size / 1024),
                            })}
                          </span>
                          <Button
                            type="button"
                            variant="outline"
                            className="min-h-11 min-w-11 whitespace-normal"
                            aria-label={t(locale, "onboarding.fileRemove", { name: file.name })}
                            onClick={() => {
                              clearRemoteCvConsent();
                              setFiles((current) =>
                                current.filter((entry) => entry.name !== file.name),
                              );
                            }}
                          >
                            ×
                          </Button>
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}
                <label className="onboarding-field">
                  <span>{t(locale, "onboarding.pasteLabel")}</span>
                  <Textarea
                    className="onboarding-textarea"
                    value={pasteText}
                    onChange={(event) => {
                      clearRemoteCvConsent();
                      setPasteText(event.target.value);
                    }}
                    aria-describedby="cv-paste-hint"
                  />
                </label>
                <p className="onboarding-hint" id="cv-paste-hint">
                  {t(locale, "onboarding.pasteHint")}
                </p>
                <p className="onboarding-hint">
                  {/* A new tab keeps the pasted CV on this step. */}
                  <Link className="underline" href={localePath(locale, "/legal/privacy")} target="_blank" rel="noopener">
                    {onboardingPathCopy[locale]["onboardingPath.privacy"]}
                  </Link>
                </p>
                {files.length === 0 && !pasteText.trim() && profileIsEmpty(profileNow) && !status?.profile ? (
                  <ProfileHelp locale={locale} />
                ) : null}
                {selectedTarget !== null ? (
                  <div className="onboarding-field" data-testid="onboarding-stored-model">
                    <p className="onboarding-hint">{t(locale, "onboarding.storedModel.intro")}</p>
                    <p className="onboarding-hint" data-testid="onboarding-stored-model-target">
                      {t(locale, selectedTarget.remote
                        ? "onboarding.storedModel.target"
                        : "onboarding.storedModel.localTarget", {
                        target: modelTargetLabel(locale, selectedTarget),
                      })}
                    </p>
                    {remoteTarget !== null ? (
                      <label className="onboarding-field" htmlFor="onboarding-stored-cv-consent">
                        <span className="flex items-start gap-2">
                          <input
                            id="onboarding-stored-cv-consent"
                            type="checkbox"
                            checked={confirmRemoteCv}
                            onChange={(event) => {
                              remoteCvConsentRef.current = event.target.checked;
                              setConfirmRemoteCv(event.target.checked);
                            }}
                            disabled={busy !== null}
                            aria-describedby="onboarding-stored-cv-consent-hint"
                            className="mt-1"
                          />
                          <span>
                            {t(locale, "onboarding.remoteCvConsent")}
                            <span
                              className="onboarding-hint block"
                              id="onboarding-stored-cv-consent-hint"
                            >
                              {t(locale, "onboarding.remoteCvConsentHint")}
                            </span>
                          </span>
                        </span>
                      </label>
                    ) : null}
                    <Link className="onboarding-hint" href={localePath(locale, "/settings")}>
                      {t(locale, "onboarding.storedModel.change")}
                    </Link>
                  </div>
                ) : null}
                {!optedOut && storedModel === undefined ? (
                  <div className="onboarding-field" data-testid="onboarding-stored-model-status">
                    <p className="onboarding-hint" role="status">
                      {t(locale, storedModelLoading
                        ? "onboarding.storedModel.loading"
                        : "onboarding.error.model_target_unknown")}
                    </p>
                    {!storedModelLoading ? (
                      <Button
                        type="button"
                        variant="outline"
                        className="min-h-11 min-w-11 whitespace-normal"
                        onClick={() => void loadStoredModel()}
                        disabled={busy !== null || startStatus.kind === "checking"}
                      >
                        {t(locale, "onboarding.storedModel.retry")}
                      </Button>
                    ) : null}
                    <Link className="onboarding-hint" href={localePath(locale, "/settings")}>
                      {t(locale, "onboarding.openSettings")}
                    </Link>
                  </div>
                ) : null}
                {!optedOut && storedModel === null ? (
                  <div className="onboarding-field">
                    <p className="onboarding-hint">{t(locale, "onboarding.error.model_not_configured")}</p>
                    <Link className="onboarding-hint" href={localePath(locale, "/settings")}>
                      {t(locale, "onboarding.openSettings")}
                    </Link>
                  </div>
                ) : null}
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    type="button"
                    className="min-h-11 min-w-11 whitespace-normal transition-none!"
                    onClick={() => void handleExtract(true)}
                    aria-busy={busy === "extract" ? "true" : undefined}
                    disabled={busy !== null || (!optedOut && storedModelLoading)}
                  >
                    {busy === "extract"
                      ? tw(locale, "wave3.reading")
                      : tw(locale, "wave3.readCv")}
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    className="min-h-11 min-w-11 whitespace-normal"
                    onClick={() => {
                      clearRemoteCvConsent();
                      focusStepRef.current = "profile";
                      setProfileStage("check");
                      setFocusNonce((value) => value + 1);
                    }}
                    disabled={busy !== null}
                  >
                    {tw(locale, "wave3.enterManually")}
                  </Button>
                </div>

                {clientIssues.length > 0 ? (
                  <ul className="onboarding-errors" role="alert">
                    {clientIssues.map((issue, index) => (
                      <li key={`${issue.code}-${index}`}>
                        {issue.code === "too_many_files" || issue.code === "total_too_large"
                          ? t(locale, errorMessageKey(issue.code))
                          : t(locale, "onboarding.errorWithFile", {
                              file: "file" in issue ? issue.file : "",
                              message: t(locale, errorMessageKey(issue.code)),
                            })}
                      </li>
                    ))}
                  </ul>
                ) : null}

                {apiErrors.length > 0 ? (
                  <div className="onboarding-recovery" data-testid="extraction-errors">
                    <h3>{t(locale, "onboarding.fileErrors")}</h3>
                    <ul className="onboarding-errors" role="alert">
                      {apiErrors.map((error, index) => (
                        <li key={`${error.code}-${error.file ?? ""}-${index}`}>
                          {error.file
                            ? t(locale, "onboarding.errorWithFile", {
                                file: error.file,
                                message: t(locale, errorMessageKey(error.code)),
                              })
                            : t(locale, errorMessageKey(error.code))}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                {recoveryVisible ? (
                  <div className="onboarding-recovery" data-testid="onboarding-recovery">
                    <h3>{t(locale, "onboarding.recoveryHeading")}</h3>
                    <p>{t(locale, "onboarding.recoveryBody")}</p>
                    {serverErrors.length > 0 ? (
                      <>
                        <h4>{t(locale, "onboarding.fileErrors")}</h4>
                        <ul className="onboarding-errors" role="alert">
                          {serverErrors.map((error, index) => (
                            <li key={`${error.code}-${error.file ?? ""}-${index}`}>
                              {error.file
                                ? t(locale, "onboarding.errorWithFile", {
                                    file: error.file,
                                    message: t(locale, errorMessageKey(error.code)),
                                  })
                                : t(locale, errorMessageKey(error.code))}
                            </li>
                          ))}
                        </ul>
                        {serverErrors.some((error) => error.code === "model_not_configured") ? (
                          <p>
                            <Button asChild variant="outline" className="min-h-11 min-w-11 whitespace-normal">
                              <Link
                                href={localePath(locale, "/settings")}
                                data-testid="onboarding-open-settings"
                              >
                                {t(locale, "onboarding.openSettings")}
                              </Link>
                            </Button>
                          </p>
                        ) : null}
                      </>
                    ) : null}
                  </div>
                ) : null}
              </section>
            </div>
          ) : null}

          {activeStep === "profile" && profileStage === "check" ? (
            <div
              className="onboarding-step"
              data-testid="onboarding-step-check"
              id="onboarding-step-check"
              tabIndex={-1}
            >
              {reviewMode ? (
                <section className="shell-panel onboarding-panel" aria-labelledby="review-heading">
                  <h2 id="review-heading">{tw(locale, "wave3.checkTitle")}</h2>
                  <p className="shell-lede">{tw(locale, "wave3.checkLede")}</p>
                  <p className="onboarding-hint" role="status">
                    {t(locale, "onboarding.extractionOk")}
                  </p>
                  <div className="space-y-3">
                    {reviewCard(
                      "identity",
                      tw(locale, "wave3.card.identity"),
                      [form.fullName, form.headline]
                        .map((value) => value.trim())
                        .filter(Boolean)
                        .join(" · "),
                      <>
                        {profileTextField("fullName", "onboarding.field.fullName")}
                        {profileTextField("headline", "onboarding.field.headline")}
                      </>,
                    )}
                    {reviewCard(
                      "roles",
                      tw(locale, "wave3.card.roles"),
                      [form.roles, form.locations, workModeLabels]
                        .map((value) => value.trim())
                        .filter(Boolean)
                        .join(" · "),
                      <>
                        {profileTextField(
                          "roles",
                          "onboarding.field.roles",
                          "onboarding.field.rolesHint",
                        )}
                        {profileTextField(
                          "locations",
                          "onboarding.field.locations",
                          "onboarding.field.locationsHint",
                        )}
                        {workModesField()}
                      </>,
                    )}
                    {reviewCard(
                      "skills",
                      tw(locale, "wave3.card.skills"),
                      form.skills,
                      profileTextField(
                        "skills",
                        "onboarding.field.skills",
                        "onboarding.field.skillsHint",
                      ),
                    )}
                    {reviewCard(
                      "summary",
                      tw(locale, "wave3.card.summary"),
                      form.summary,
                      summaryField(),
                    )}
                    {reviewCard(
                      "salary",
                      tw(locale, "wave3.card.salary"),
                      salaryDisplay,
                      salaryFields(),
                    )}
                  </div>
                </section>
              ) : (
                fullProfileForm
              )}
            </div>
          ) : null}

          {connectStep ? (
            <section
              className="shell-panel onboarding-panel"
              data-testid="onboarding-step-connect"
              id="onboarding-step-connect"
              tabIndex={-1}
              aria-labelledby="connect-heading"
            >
              <h2 id="connect-heading">{tw(locale, "wave3.connectTitle")}</h2>
              <p className="shell-lede">{tw(locale, "wave3.connectLede")}</p>

              <fieldset
                className="onboarding-fieldset"
                data-testid="onboarding-step-sources"
                aria-labelledby="sources-heading"
              >
                <legend id="sources-heading">
                  {t(locale, "onboarding.sourcesHeading")}
                </legend>
                <p className="onboarding-hint">{t(locale, "onboarding.sourcesLede")}</p>
                <div className="onboarding-checkboxes">
                  {SOURCE_NAMES.map((source) => (
                    <label key={source} className="onboarding-checkbox">
                      <Checkbox
                        checked={sources[source]}
                        disabled={UNAVAILABLE_SOURCES.has(source) && !sources[source]}
                        onCheckedChange={(checked) => {
                          setSourcesTouched(true);
                          setSources({ ...sources, [source]: checked === true });
                        }}
                      />
                      <span>
                        {t(locale, SOURCE_LABEL_KEYS[source])}
                        {UNAVAILABLE_SOURCES.has(source) ? (
                          <span className="onboarding-hint"> · {t(locale, "onboarding.source.ashbyUnavailable")}</span>
                        ) : null}
                      </span>
                    </label>
                  ))}
                </div>
              </fieldset>

              <div>
                <label className="onboarding-checkbox">
                  <Checkbox checked={reviewBoards} onCheckedChange={(v) => setReviewBoards(v === true)}
                    aria-describedby="company-pack-hint" />
                  <span>{companyCopy[locale].opt}</span>
                </label>
                <p className="onboarding-hint" id="company-pack-hint">{companyCopy[locale].later}</p>
              </div>

              <section aria-labelledby="ai-heading" data-testid="onboarding-step-ai">
                <h3 id="ai-heading" className="onboarding-subheading">
                  {t(locale, "onboarding.aiHeading")}
                </h3>
                <p className="onboarding-hint">{t(locale, "onboarding.aiLede")}</p>
                <fieldset className="onboarding-fieldset" data-testid="onboarding-one-tap">
                  <legend>{tp(locale, "onboardingPath.title")}</legend>
                  <p className="onboarding-hint">{tp(locale, "onboardingPath.lede")}</p>
                  <label className="onboarding-field">
                    <span>{tp(locale, "onboardingPath.keyLabel")}</span>
                    <div className="flex flex-wrap gap-2">
                      <Input
                        className="onboarding-input flex-1"
                        type="password"
                        value={startKey}
                        onChange={(event) => {
                          setStartKey(event.target.value);
                          setStartStatus({ kind: "idle" });
                        }}
                        placeholder={tp(locale, "onboardingPath.keyPlaceholder")}
                        autoComplete="new-password"
                        aria-describedby="onboarding-path-key-hint"
                      />
                      <Button
                        type="button"
                        variant="outline"
                        className="min-h-11 min-w-11 whitespace-normal"
                        onClick={() => void checkStartKey()}
                        aria-busy={startStatus.kind === "checking" ? "true" : undefined}
                        disabled={startStatus.kind === "checking"}
                      >
                        {startStatus.kind === "checking"
                          ? tp(locale, "onboardingPath.checking")
                          : tp(locale, "onboardingPath.check")}
                      </Button>
                    </div>
                    <span className="onboarding-hint" id="onboarding-path-key-hint">
                      {tp(locale, "onboardingPath.keyHint")}{" "}
                      <a href={OPENROUTER_KEYS_PAGE} target="_blank" rel="noreferrer">
                        {tp(locale, "onboardingPath.getKey")}
                      </a>
                    </span>
                  </label>
                  {startStatus.kind === "invalid" ? (
                    <p className="onboarding-hint" role="alert">
                      {tp(locale, "onboardingPath.invalidKey")}
                    </p>
                  ) : null}
                  {startStatus.kind === "error" ? (
                    <p className="onboarding-hint" role="alert">
                      {tp(locale, "onboardingPath.saveFailed")}
                    </p>
                  ) : null}
                  {startStatus.kind === "ready" ? (
                    <div className="onboarding-hint" role="status">
                      <p>{tp(locale, "onboardingPath.checked")}</p>
                      {!startStatus.catalog || !recommendation ? (
                        <p>{tp(locale, "onboardingPath.catalogUnavailable")}</p>
                      ) : null}
                      {recommendation?.key.status === "unauthorized" ? (
                        <p role="alert">{tp(locale, "onboardingPath.keyUnauthorized")}</p>
                      ) : null}
                      {recommendation?.key.status === "unreachable" ? (
                        <p>{tp(locale, "onboardingPath.keyUnreachable")}</p>
                      ) : null}
                      {recommendation?.key.status === "ok" ? (
                        <>
                          <p>
                            {tp(locale, "onboardingPath.budget", {
                              requests: recommendation.key.requests_today,
                              rate: recommendation.key.requests_per_minute,
                            })}
                          </p>
                          <p>
                            {recommendation.key.limit_usd !== null &&
                            recommendation.key.limit_remaining_usd !== null
                              ? tp(locale, "onboardingPath.limit", {
                                  remaining: formatMoney(
                                    locale,
                                    recommendation.key.limit_remaining_usd,
                                  ),
                                  limit: formatMoney(locale, recommendation.key.limit_usd),
                                })
                              : recommendation.key.limit_usd === null &&
                                  recommendation.key.limit_remaining_usd === null
                                ? tp(locale, "onboardingPath.noLimit")
                                : tp(locale, "onboardingPath.limitUnknown")}
                          </p>
                          {recommendation.key.requests_today <= 50 ? (
                            <p>{tp(locale, "onboardingPath.budgetPurchaseHint")}</p>
                          ) : null}
                        </>
                      ) : null}
                      {recommendation && recommendation.models.length > 0 ? (
                        <>
                          <p>{tp(locale, "onboardingPath.modelsTitle")}</p>
                          <ul>
                            {recommendation.models.map((option) => (
                              <li key={option.id}>
                                <code>{option.id}</code>{" "}
                                {tp(locale, "onboardingPath.context", {
                                  count: option.context_length,
                                })}
                                {option.id === recommendation.recommended_model
                                  ? ` — ${tp(locale, "onboardingPath.recommended")}`
                                  : ""}
                              </li>
                            ))}
                          </ul>
                        </>
                      ) : null}
                      <p>{tp(locale, "onboardingPath.applied")}</p>
                      <p>{tp(locale, "onboardingPath.ready")}</p>
                    </div>
                  ) : null}
                </fieldset>
                <label className="onboarding-field">
                  <span>{t(locale, "onboarding.providerLabel")}</span>
                  <NativeSelect
                    className="control onboarding-input"
                    value={providerExplicit ? provider : "stored"}
                    onChange={(event) => {
                      const next = event.target.value;
                      setProviderTouched(true);
                      clearRemoteCvConsent();
                      if (next === "stored") {
                        setProviderExplicit(false);
                        return;
                      }
                      setProviderExplicit(true);
                      setProvider(next as OnboardingProvider);
                      if (next === "none") {
                        setModel("");
                      }
                    }}
                  >
                    <option value="stored">{t(locale, "onboarding.provider.stored")}</option>
                    {LLM_PROVIDERS.map((option) => (
                      <option key={option} value={option}>
                        {t(locale, PROVIDER_LABEL_KEYS[option])}
                      </option>
                    ))}
                  </NativeSelect>
                </label>
                <label className="onboarding-field">
                  <span>{t(locale, "onboarding.modelLabel")}</span>
                  <Input
                    className="onboarding-input"
                    value={providerExplicit ? model : storedModel?.model ?? ""}
                    disabled={!providerExplicit || provider === "none"}
                    onChange={(event) => {
                      setProviderTouched(true);
                      setProviderExplicit(true);
                      clearRemoteCvConsent();
                      setModel(event.target.value);
                    }}
                    aria-describedby="model-hint"
                  />
                  <span className="onboarding-hint" id="model-hint">
                    {t(locale, "onboarding.modelHint")}
                  </span>
                </label>
                <p className="onboarding-hint">{t(locale, "onboarding.aiHonest")}</p>
              </section>
            </section>
          ) : null}

          <div className="onboarding-actions">
            {!(activeStep === "profile" && profileStage === "upload") ? (
              <Button
                type="button"
                variant="outline"
                className="min-h-11 min-w-11 whitespace-normal"
                onClick={() => void handleBack()}
                disabled={busy !== null}
              >
                <ArrowLeft aria-hidden className="rtl:rotate-180" /> {t(locale, "onboarding.back")}
              </Button>
            ) : null}
            {!editingInitialized ? (
              <>
                <Button
                  type="button"
                  variant="ghost"
                  className="min-h-11 min-w-11 whitespace-normal"
                  onClick={() => void handleSkip(activeStep)}
                  aria-busy={busy === "skip" ? "true" : undefined}
                  disabled={busy !== null}
                >
                  {t(locale, "onboarding.skipStep")}
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  className="min-h-11 min-w-11 whitespace-normal"
                  onClick={() => void handleSkipAll()}
                  aria-busy={busy === "skipAll" ? "true" : undefined}
                  disabled={busy !== null}
                >
                  {t(locale, "onboarding.skipAll")}
                </Button>
              </>
            ) : null}
            {connectStep ? (
              <Button
                type="button"
                className="min-h-11 min-w-11 whitespace-normal"
                onClick={() => void finish()}
                aria-busy={busy === "finish" ? "true" : undefined}
                disabled={busy !== null}
              >
                <Check aria-hidden />
                {busy === "finish"
                  ? t(locale, "onboarding.finishing")
                  : tw(locale, "wave3.finish")}
              </Button>
            ) : activeStep === "profile" && profileStage === "check" ? (
              <Button
                type="button"
                className="min-h-11 min-w-11 whitespace-normal"
                onClick={() => void handleContinue()}
                disabled={busy !== null}
              >
                {tw(locale, "wave3.looksRight")} <ArrowRight aria-hidden className="rtl:rotate-180" />
              </Button>
            ) : null}
          </div>
        </section>
      ) : null}
    </AppShell>
  );
}
