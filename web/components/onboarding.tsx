"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";

import { AppShell } from "@/components/app-shell";
import { t, localePath, type Locale, type MessageKey } from "@/i18n";
import { useAccount } from "@/lib/account";
import {
  LLM_PROVIDERS,
  ONBOARDING_STEPS,
  SOURCE_NAMES,
  SUPPORTED_EXTENSIONS,
  OnboardingRequestError,
  commitOnboarding,
  conflictVersionOf,
  extractOnboarding,
  fileToBase64,
  getOnboardingStatus,
  resetOnboarding,
  skipOnboarding,
  validateSelectedFiles,
  type CandidateProfile,
  type ClientFileIssue,
  type CommitBody,
  type OnboardingError,
  type OnboardingProvider,
  type OnboardingStatus,
  type OnboardingStep,
  type SalaryPeriod,
  type SourceName,
  type WorkMode,
} from "@/lib/onboarding";

type Screen = "loading" | "error" | "flow" | "completed";
type DraftState = "idle" | "saving" | "saved" | "error";
type Busy = "extract" | "skip" | "skipAll" | "finish" | "reset" | null;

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

const ERROR_KEYS: Record<string, MessageKey> = {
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
  return value
    .split(",")
    .map((entry) => entry.trim())
    .filter(Boolean);
}

function joinList(values: string[] | null | undefined): string {
  return (values ?? []).join(", ");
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

function positiveInteger(value: string): number | null {
  if (!/^\d+$/.test(value.trim())) {
    return null;
  }
  const parsed = Number.parseInt(value, 10);
  return parsed > 0 ? parsed : null;
}

function profileFromForm(form: FormProfile): CandidateProfile {
  const minimum = positiveInteger(form.salaryMinimum);
  const maximum = positiveInteger(form.salaryMaximum);
  const currency = /^[A-Z]{3}$/.test(form.salaryCurrency.trim().toUpperCase())
    ? form.salaryCurrency.trim().toUpperCase()
    : "USD";
  const salary =
    minimum === null
      ? null
      : {
          minimum,
          maximum: maximum !== null && maximum >= minimum ? maximum : null,
          currency,
          period: form.salaryPeriod,
        };
  return {
    full_name: form.fullName.trim() || null,
    headline: form.headline.trim() || null,
    seniority: null,
    role_titles: splitList(form.roles),
    locations: splitList(form.locations),
    work_modes: [...form.workModes],
    skills: splitList(form.skills),
    summary: form.summary.trim() || null,
    salary,
    equity: null,
    dealbreakers: [],
  };
}

function profileIsEmpty(profile: CandidateProfile): boolean {
  return (
    profile.full_name === null &&
    profile.headline === null &&
    profile.role_titles.length === 0 &&
    profile.locations.length === 0 &&
    profile.work_modes.length === 0 &&
    profile.skills.length === 0 &&
    profile.summary === null &&
    profile.salary === null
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
  sources: Record<SourceName, boolean>;
  sourcesTouched: boolean;
  provider: OnboardingProvider;
  providerTouched: boolean;
  model: string;
}): string {
  return JSON.stringify({
    form: input.form,
    sources: input.sourcesTouched ? input.sources : null,
    provider: input.providerTouched ? input.provider : null,
    model: input.providerTouched ? input.model : null,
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
  sources: Record<SourceName, boolean>;
  sourcesTouched: boolean;
  provider: OnboardingProvider;
  providerTouched: boolean;
  model: string;
  completedSteps: OnboardingStep[];
  skippedSteps: OnboardingStep[];
  status: OnboardingStatus | null;
};

function buildCommitBody(
  snapshot: Snapshot,
  complete: boolean,
  overrideVersion?: number,
): CommitBody {
  const profile = profileFromForm(snapshot.form);
  const hasProfile = !profileIsEmpty(profile);
  const skipped = new Set(snapshot.skippedSteps);
  const includeSources = snapshot.sourcesTouched && !skipped.has("sources");
  const completed = new Set<OnboardingStep>(snapshot.completedSteps);
  if (hasProfile) {
    completed.add("profile");
  }
  if (includeSources) {
    completed.add("sources");
  }
  if (complete || snapshot.providerTouched) {
    completed.add("ai");
  }
  const body: CommitBody = {
    complete,
    completed_steps: ONBOARDING_STEPS.filter((step) => completed.has(step)),
    skipped_steps: ONBOARDING_STEPS.filter((step) => skipped.has(step)),
  };
  if (hasProfile) {
    body.profile = profile;
  }
  if (includeSources) {
    body.sources = { ...snapshot.sources };
  }
  if (complete || snapshot.providerTouched) {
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

function stepStateKey(
  step: OnboardingStep,
  activeStep: OnboardingStep,
  completed: Set<string>,
  skipped: Set<string>,
): MessageKey {
  if (completed.has(step)) {
    return "onboarding.stepState.completed";
  }
  if (skipped.has(step)) {
    return "onboarding.stepState.skipped";
  }
  if (step === activeStep) {
    return "onboarding.stepState.current";
  }
  return "onboarding.stepState.pending";
}

export default function Onboarding({ locale }: { locale: Locale }) {
  const router = useRouter();
  const account = useAccount();

  const [screen, setScreen] = useState<Screen>("loading");
  const [loadToken, setLoadToken] = useState(0);
  const [status, setStatus] = useState<OnboardingStatus | null>(null);
  const [activeStep, setActiveStep] = useState<OnboardingStep>("profile");
  const [form, setForm] = useState<FormProfile>({ ...EMPTY_FORM, workModes: [] });
  const [files, setFiles] = useState<File[]>([]);
  const [pasteText, setPasteText] = useState("");
  const [clientIssues, setClientIssues] = useState<ClientFileIssue[]>([]);
  const [serverErrors, setServerErrors] = useState<OnboardingError[]>([]);
  const [recovery, setRecovery] = useState<string[]>([]);
  const [sources, setSources] = useState<Record<SourceName, boolean>>(ALL_SOURCES_OFF);
  const [sourcesTouched, setSourcesTouched] = useState(false);
  const [provider, setProvider] = useState<OnboardingProvider>("none");
  const [model, setModel] = useState("");
  const [providerTouched, setProviderTouched] = useState(false);
  const [completedSteps, setCompletedSteps] = useState<OnboardingStep[]>([]);
  const [skippedSteps, setSkippedSteps] = useState<OnboardingStep[]>([]);
  const [draftState, setDraftState] = useState<DraftState>("idle");
  const [busy, setBusy] = useState<Busy>(null);
  const [actionError, setActionError] = useState<MessageKey | null>(null);
  const [conflictVersion, setConflictVersion] = useState<number | null>(null);
  const [settingsPending, setSettingsPending] = useState(false);
  const [notice, setNotice] = useState<MessageKey | null>(null);

  const lastSavedSignature = useRef<string | null>(null);
  const savingRef = useRef(false);

  const latest = useRef<Snapshot>({
    form,
    sources,
    sourcesTouched,
    provider,
    providerTouched,
    model,
    completedSteps,
    skippedSteps,
    status,
  });

  useEffect(() => {
    latest.current = {
      form,
      sources,
      sourcesTouched,
      provider,
      providerTouched,
      model,
      completedSteps,
      skippedSteps,
      status,
    };
  }, [
    form,
    sources,
    sourcesTouched,
    provider,
    providerTouched,
    model,
    completedSteps,
    skippedSteps,
    status,
  ]);

  const hydrateFrom = useCallback((next: OnboardingStatus) => {
    const draft = next.draft;
    const profile = draft?.extracted ?? next.profile ?? next.sample_profile ?? null;
    const nextForm = formFromProfile(profile);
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
      next.settings?.onboarding.llm_provider !== null &&
        next.settings?.onboarding.llm_provider !== undefined;

    setStatus(next);
    setForm(nextForm);
    setFiles([]);
    setPasteText(draft?.paste_text ?? "");
    setClientIssues([]);
    setServerErrors(draft?.errors ?? []);
    setRecovery(draft?.recovery ?? next.recovery ?? []);
    setSources(nextSources);
    setSourcesTouched(nextSourcesTouched);
    setProvider(nextProvider);
    setModel(nextModel);
    setProviderTouched(nextProviderTouched);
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
    setConflictVersion(null);
    setSettingsPending(false);
    setNotice(null);
    setActiveStep(draft?.current_step ?? "profile");
    setScreen(next.initialized ? "completed" : "flow");
    lastSavedSignature.current = signatureOf({
      form: nextForm,
      sources: nextSources,
      sourcesTouched: nextSourcesTouched,
      provider: nextProvider,
      providerTouched: nextProviderTouched,
      model: nextModel,
    });
  }, []);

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

  const formSignature = useMemo(
    () =>
      signatureOf({
        form,
        sources,
        sourcesTouched,
        provider,
        providerTouched,
        model,
      }),
    [form, sources, sourcesTouched, provider, providerTouched, model],
  );

  const applyCommitStatus = useCallback((next: OnboardingStatus) => {
    setStatus(next);
    setCompletedSteps((current) =>
      mergeSteps(current, next.draft?.completed_steps ?? next.settings?.onboarding.completed_steps),
    );
    setSkippedSteps((current) =>
      mergeSteps(current, next.draft?.skipped_steps ?? next.settings?.onboarding.skipped_steps),
    );
  }, []);

  const flushDraft = useCallback(async (): Promise<boolean> => {
    if (savingRef.current) {
      return false;
    }
    const snapshot = latest.current;
    const signature = signatureOf(snapshot);
    if (signature === lastSavedSignature.current) {
      return true;
    }
    savingRef.current = true;
    setDraftState("saving");
    try {
      const next = await commitOnboarding(buildCommitBody(snapshot, false));
      lastSavedSignature.current = signature;
      applyCommitStatus(next);
      setDraftState("saved");
      setActionError(null);
      setConflictVersion(null);
      setSettingsPending(false);
      return true;
    } catch (error) {
      if (error instanceof OnboardingRequestError && error.status === 409) {
        const version = conflictVersionOf(error);
        if (version !== null) {
          setConflictVersion(version);
        }
      } else if (error instanceof OnboardingRequestError && error.status === 503) {
        setSettingsPending(true);
      }
      setDraftState("error");
      return false;
    } finally {
      savingRef.current = false;
    }
  }, [applyCommitStatus]);

  useEffect(() => {
    if (screen !== "flow") {
      return;
    }
    if (formSignature === lastSavedSignature.current) {
      return;
    }
    const timer = setTimeout(() => {
      void flushDraft();
    }, 700);
    return () => clearTimeout(timer);
  }, [formSignature, screen, flushDraft]);

  const applyExtractionStatus = useCallback((next: OnboardingStatus) => {
    const draft = next.draft;
    setStatus(next);
    const extracted = draft?.extracted ?? next.profile;
    const nextForm = extracted ? formFromProfile(extracted) : null;
    if (nextForm) {
      setForm(nextForm);
    }
    setServerErrors(draft?.errors ?? []);
    setRecovery(draft?.recovery ?? []);
    setPasteText(draft?.paste_text ?? "");
    setCompletedSteps(mergeSteps(next.settings?.onboarding.completed_steps, draft?.completed_steps));
    setSkippedSteps(mergeSteps(next.settings?.onboarding.skipped_steps, draft?.skipped_steps));
    if (nextForm) {
      lastSavedSignature.current = signatureOf({
        form: nextForm,
        sources: latest.current.sources,
        sourcesTouched: latest.current.sourcesTouched,
        provider: latest.current.provider,
        providerTouched: latest.current.providerTouched,
        model: latest.current.model,
      });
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
      setFiles(result.accepted);
    }
  };

  const handleExtract = async () => {
    if (busy !== null) {
      return;
    }
    setBusy("extract");
    setActionError(null);
    setClientIssues([]);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 120_000);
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
          provider,
          model: provider === "none" ? null : model.trim() || null,
        },
        controller.signal,
      );
      applyExtractionStatus(next);
      if (next.draft?.extraction_status === "ok") {
        setNotice("onboarding.extractionOk");
      }
    } catch (error) {
      if (error instanceof Error && error.name === "AbortError") {
        setActionError("onboarding.error.timeout");
      } else if (
        error instanceof OnboardingRequestError &&
        error.code !== null &&
        ERROR_KEYS[error.code] !== undefined
      ) {
        setActionError(ERROR_KEYS[error.code]);
      } else {
        setActionError("onboarding.error.generic");
      }
    } finally {
      clearTimeout(timer);
      setFiles([]);
      setBusy(null);
    }
  };

  const handleContinue = async () => {
    if (activeStep === "profile") {
      await flushDraft();
      setActiveStep("sources");
      return;
    }
    if (activeStep === "sources") {
      setSourcesTouched(true);
      latest.current = { ...latest.current, sourcesTouched: true };
      await flushDraft();
      setActiveStep("ai");
    }
  };

  const handleBack = async () => {
    const index = ONBOARDING_STEPS.indexOf(activeStep);
    if (index > 0) {
      await flushDraft();
      setActiveStep(ONBOARDING_STEPS[index - 1]);
    }
  };

  const handleSkip = async (step: OnboardingStep) => {
    if (busy !== null) {
      return;
    }
    setBusy("skip");
    setActionError(null);
    try {
      await flushDraft();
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
      setActiveStep(
        nextStepAfter(step, new Set(nextCompleted), new Set(nextSkipped)),
      );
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
    setBusy("skipAll");
    setActionError(null);
    try {
      const next = await skipOnboarding([...ONBOARDING_STEPS]);
      setStatus(next);
      router.replace(localePath(locale, "/"));
    } catch {
      setActionError("onboarding.skipError");
    } finally {
      setBusy(null);
    }
  };

  const finish = async (overrideVersion?: number) => {
    if (busy !== null) {
      return;
    }
    setBusy("finish");
    setActionError(null);
    setConflictVersion(null);
    setSettingsPending(false);
    try {
      const snapshot = latest.current;
      await commitOnboarding(buildCommitBody(snapshot, true, overrideVersion));
      router.replace(localePath(locale, "/"));
    } catch (error) {
      if (error instanceof OnboardingRequestError && error.status === 409) {
        const version = conflictVersionOf(error);
        setConflictVersion(version);
        setActiveStep("profile");
      } else if (error instanceof OnboardingRequestError && error.status === 503) {
        setSettingsPending(true);
      } else {
        setActionError("onboarding.commitError");
      }
    } finally {
      setBusy(null);
    }
  };

  const handleReset = async () => {
    if (busy !== null) {
      return;
    }
    setBusy("reset");
    setActionError(null);
    try {
      const next = await resetOnboarding();
      setStatus(next);
      setForm({ ...EMPTY_FORM, workModes: [] });
      setFiles([]);
      setPasteText("");
      setClientIssues([]);
      setServerErrors([]);
      setRecovery([]);
      setSources({ ...ALL_SOURCES_OFF, ...(next.settings?.sources ?? {}) });
      setSourcesTouched(false);
      setProvider(next.settings?.onboarding.llm_provider ?? "none");
      setModel(next.settings?.onboarding.llm_model ?? "");
      setProviderTouched(false);
      setCompletedSteps([]);
      setSkippedSteps([]);
      setActiveStep("profile");
      setDraftState("idle");
      setConflictVersion(null);
      setSettingsPending(false);
      setNotice("onboarding.resetDone");
      lastSavedSignature.current = signatureOf({
        form: { ...EMPTY_FORM, workModes: [] },
        sources: { ...ALL_SOURCES_OFF, ...(next.settings?.sources ?? {}) },
        sourcesTouched: false,
        provider: next.settings?.onboarding.llm_provider ?? "none",
        providerTouched: false,
        model: next.settings?.onboarding.llm_model ?? "",
      });
    } catch {
      setActionError("onboarding.commitError");
    } finally {
      setBusy(null);
    }
  };

  const handleEdit = () => {
    const nextSourcesTouched = true;
    const nextProviderTouched = true;
    setSourcesTouched(nextSourcesTouched);
    setProviderTouched(nextProviderTouched);
    lastSavedSignature.current = signatureOf({
      form,
      sources,
      sourcesTouched: nextSourcesTouched,
      provider,
      providerTouched: nextProviderTouched,
      model,
    });
    setActiveStep("profile");
    setScreen("flow");
  };

  const toggleWorkMode = (mode: WorkMode) => {
    setForm((current) => ({
      ...current,
      workModes: current.workModes.includes(mode)
        ? current.workModes.filter((entry) => entry !== mode)
        : [...current.workModes, mode],
    }));
  };

  const completedSet = new Set<string>(completedSteps);
  const skippedSet = new Set<string>(skippedSteps);
  const draftStatusText =
    draftState === "saving"
      ? t(locale, "onboarding.save.saving")
      : draftState === "saved"
        ? t(locale, "onboarding.save.saved")
        : draftState === "error"
          ? t(locale, "onboarding.save.error")
          : t(locale, "onboarding.draftLabel");

  const recoveryVisible = recovery.length > 0 || serverErrors.length > 0;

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
            <button
              type="button"
              className="control"
              onClick={() => {
                setScreen("loading");
                setLoadToken((value) => value + 1);
              }}
            >
              {t(locale, "onboarding.retry")}
            </button>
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
            <Link className="control" href={localePath(locale, "/")}>
              {t(locale, "onboarding.completed.today")}
            </Link>
            <button type="button" className="control" onClick={handleEdit}>
              {t(locale, "onboarding.completed.edit")}
            </button>
          </div>
        </section>
      ) : null}

      {screen === "flow" ? (
        <section className="shell-page onboarding-page" aria-labelledby="onboarding-heading">
          <div>
            <h1 id="onboarding-heading">{t(locale, "onboarding.title")}</h1>
            <p className="shell-lede">{t(locale, "onboarding.lede")}</p>
          </div>

          <nav aria-label={t(locale, "onboarding.progressLabel")}>
            <ol className="onboarding-progress" data-testid="onboarding-progress">
              {ONBOARDING_STEPS.map((step) => {
                const stateKey = stepStateKey(
                  step,
                  activeStep,
                  completedSet,
                  skippedSet,
                );
                return (
                  <li key={step}>
                    <button
                      type="button"
                      className="control onboarding-progress-step"
                      aria-current={step === activeStep ? "step" : undefined}
                      data-state={stateKey}
                      onClick={() => setActiveStep(step)}
                    >
                      <span>{t(locale, `onboarding.step.${step}` as MessageKey)}</span>
                      <span className="onboarding-step-state">{t(locale, stateKey)}</span>
                    </button>
                  </li>
                );
              })}
            </ol>
          </nav>

          <div className="onboarding-status-row">
            <p className="onboarding-draft-label">
              {t(locale, "onboarding.draftLabel")}:{" "}
              <span
                data-testid="draft-status"
                role="status"
                aria-live="polite"
                data-state={draftState}
              >
                {draftStatusText}
              </span>
            </p>
            <button
              type="button"
              className="control"
              onClick={handleReset}
              aria-busy={busy === "reset" ? "true" : undefined}
              disabled={busy !== null}
            >
              {t(locale, "onboarding.reset")}
            </button>
          </div>
          <p className="onboarding-hint">{t(locale, "onboarding.resetNote")}</p>

          {notice ? (
            <p className="shell-panel success" role="status">
              {t(locale, notice)}
            </p>
          ) : null}

          {actionError ? (
            <p className="shell-panel error" role="alert">
              {t(locale, actionError)}
            </p>
          ) : null}

          {conflictVersion !== null ? (
            <div className="shell-panel error" data-testid="onboarding-conflict" role="alert">
              <h2>{t(locale, "onboarding.conflictHeading")}</h2>
              <p>{t(locale, "onboarding.conflictBody", { version: conflictVersion })}</p>
              <button
                type="button"
                className="control"
                onClick={() => void finish(conflictVersion)}
                disabled={busy !== null}
              >
                {t(locale, "onboarding.conflictRebase", { version: conflictVersion })}
              </button>
            </div>
          ) : null}

          {settingsPending ? (
            <div className="shell-panel error" data-testid="onboarding-pending" role="alert">
              <p>{t(locale, "onboarding.settingsPending")}</p>
              <button
                type="button"
                className="control"
                onClick={() => void finish()}
                disabled={busy !== null}
              >
                {t(locale, "onboarding.retrySave")}
              </button>
            </div>
          ) : null}

          {activeStep === "profile" ? (
            <div className="onboarding-step" data-testid="onboarding-step-profile">
              <section className="shell-panel onboarding-panel" aria-labelledby="cv-heading">
                <h2 id="cv-heading">{t(locale, "onboarding.cvHeading")}</h2>
                <p className="shell-lede">{t(locale, "onboarding.cvLede")}</p>
                <label className="onboarding-field">
                  <span>{t(locale, "onboarding.filesLabel")}</span>
                  <input
                    type="file"
                    className="control onboarding-file-input"
                    multiple
                    accept={SUPPORTED_EXTENSIONS.join(",")}
                    onChange={handleFileSelection}
                    aria-describedby="cv-files-hint"
                  />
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
                          <button
                            type="button"
                            className="control"
                            aria-label={t(locale, "onboarding.fileRemove", { name: file.name })}
                            onClick={() =>
                              setFiles((current) =>
                                current.filter((entry) => entry.name !== file.name),
                              )
                            }
                          >
                            ×
                          </button>
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}
                <label className="onboarding-field">
                  <span>{t(locale, "onboarding.pasteLabel")}</span>
                  <textarea
                    className="control onboarding-textarea"
                    value={pasteText}
                    onChange={(event) => setPasteText(event.target.value)}
                    aria-describedby="cv-paste-hint"
                  />
                </label>
                <p className="onboarding-hint" id="cv-paste-hint">
                  {t(locale, "onboarding.pasteHint")}
                </p>
                <button
                  type="button"
                  className="control"
                  onClick={() => void handleExtract()}
                  aria-busy={busy === "extract" ? "true" : undefined}
                  disabled={busy !== null}
                >
                  {busy === "extract"
                    ? t(locale, "onboarding.extracting")
                    : t(locale, "onboarding.extract")}
                </button>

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
                      </>
                    ) : null}
                  </div>
                ) : null}
              </section>

              <section className="shell-panel onboarding-panel" aria-labelledby="review-heading">
                <h2 id="review-heading">{t(locale, "onboarding.reviewHeading")}</h2>
                <p className="shell-lede">{t(locale, "onboarding.reviewLede")}</p>

                <div className="onboarding-grid">
                  <label className="onboarding-field">
                    <span>{t(locale, "onboarding.field.fullName")}</span>
                    <input
                      className="control onboarding-input"
                      value={form.fullName}
                      onChange={(event) =>
                        setForm({ ...form, fullName: event.target.value })
                      }
                    />
                  </label>
                  <label className="onboarding-field">
                    <span>{t(locale, "onboarding.field.headline")}</span>
                    <input
                      className="control onboarding-input"
                      value={form.headline}
                      onChange={(event) =>
                        setForm({ ...form, headline: event.target.value })
                      }
                    />
                  </label>
                  <label className="onboarding-field">
                    <span>{t(locale, "onboarding.field.roles")}</span>
                    <input
                      className="control onboarding-input"
                      value={form.roles}
                      onChange={(event) =>
                        setForm({ ...form, roles: event.target.value })
                      }
                      aria-describedby="roles-hint"
                    />
                    <span className="onboarding-hint" id="roles-hint">
                      {t(locale, "onboarding.field.rolesHint")}
                    </span>
                  </label>
                  <label className="onboarding-field">
                    <span>{t(locale, "onboarding.field.locations")}</span>
                    <input
                      className="control onboarding-input"
                      value={form.locations}
                      onChange={(event) =>
                        setForm({ ...form, locations: event.target.value })
                      }
                      aria-describedby="locations-hint"
                    />
                    <span className="onboarding-hint" id="locations-hint">
                      {t(locale, "onboarding.field.locationsHint")}
                    </span>
                  </label>
                </div>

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

                <label className="onboarding-field">
                  <span>{t(locale, "onboarding.field.skills")}</span>
                  <input
                    className="control onboarding-input"
                    value={form.skills}
                    onChange={(event) =>
                      setForm({ ...form, skills: event.target.value })
                    }
                    aria-describedby="skills-hint"
                  />
                  <span className="onboarding-hint" id="skills-hint">
                    {t(locale, "onboarding.field.skillsHint")}
                  </span>
                </label>

                <label className="onboarding-field">
                  <span>{t(locale, "onboarding.field.summary")}</span>
                  <textarea
                    className="control onboarding-textarea"
                    value={form.summary}
                    onChange={(event) =>
                      setForm({ ...form, summary: event.target.value })
                    }
                  />
                </label>

                <fieldset className="onboarding-fieldset">
                  <legend>{t(locale, "onboarding.salaryHeading")}</legend>
                  <div className="onboarding-grid">
                    <label className="onboarding-field">
                      <span>{t(locale, "onboarding.field.minimum")}</span>
                      <input
                        className="control onboarding-input"
                        inputMode="numeric"
                        value={form.salaryMinimum}
                        onChange={(event) =>
                          setForm({ ...form, salaryMinimum: event.target.value })
                        }
                      />
                    </label>
                    <label className="onboarding-field">
                      <span>{t(locale, "onboarding.field.maximum")}</span>
                      <input
                        className="control onboarding-input"
                        inputMode="numeric"
                        value={form.salaryMaximum}
                        onChange={(event) =>
                          setForm({ ...form, salaryMaximum: event.target.value })
                        }
                      />
                    </label>
                    <label className="onboarding-field">
                      <span>{t(locale, "onboarding.field.currency")}</span>
                      <input
                        className="control onboarding-input"
                        maxLength={3}
                        value={form.salaryCurrency}
                        onChange={(event) =>
                          setForm({
                            ...form,
                            salaryCurrency: event.target.value.toUpperCase(),
                          })
                        }
                      />
                    </label>
                    <label className="onboarding-field">
                      <span>{t(locale, "onboarding.field.period")}</span>
                      <select
                        className="control onboarding-input"
                        value={form.salaryPeriod}
                        onChange={(event) =>
                          setForm({
                            ...form,
                            salaryPeriod: event.target.value as SalaryPeriod,
                          })
                        }
                      >
                        {(["year", "month", "hour"] as SalaryPeriod[]).map((period) => (
                          <option key={period} value={period}>
                            {t(locale, `onboarding.period.${period}` as MessageKey)}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>
                  <p className="onboarding-hint">{t(locale, "onboarding.salaryHint")}</p>
                </fieldset>
              </section>
            </div>
          ) : null}

          {activeStep === "sources" ? (
            <section
              className="shell-panel onboarding-panel"
              data-testid="onboarding-step-sources"
              aria-labelledby="sources-heading"
            >
              <h2 id="sources-heading">{t(locale, "onboarding.sourcesHeading")}</h2>
              <p className="shell-lede">{t(locale, "onboarding.sourcesLede")}</p>
              <fieldset className="onboarding-fieldset">
                <legend>{t(locale, "onboarding.sourcesHeading")}</legend>
                <div className="onboarding-checkboxes">
                  {SOURCE_NAMES.map((source) => (
                    <label key={source} className="onboarding-checkbox">
                      <input
                        type="checkbox"
                        checked={sources[source]}
                        onChange={(event) => {
                          setSourcesTouched(true);
                          setSources({ ...sources, [source]: event.target.checked });
                        }}
                      />
                      <span>{t(locale, SOURCE_LABEL_KEYS[source])}</span>
                    </label>
                  ))}
                </div>
              </fieldset>
            </section>
          ) : null}

          {activeStep === "ai" ? (
            <section
              className="shell-panel onboarding-panel"
              data-testid="onboarding-step-ai"
              aria-labelledby="ai-heading"
            >
              <h2 id="ai-heading">{t(locale, "onboarding.aiHeading")}</h2>
              <p className="shell-lede">{t(locale, "onboarding.aiLede")}</p>
              <label className="onboarding-field">
                <span>{t(locale, "onboarding.providerLabel")}</span>
                <select
                  className="control onboarding-input"
                  value={provider}
                  onChange={(event) => {
                    const next = event.target.value as OnboardingProvider;
                    setProviderTouched(true);
                    setProvider(next);
                    if (next === "none") {
                      setModel("");
                    }
                  }}
                >
                  {LLM_PROVIDERS.map((option) => (
                    <option key={option} value={option}>
                      {t(locale, PROVIDER_LABEL_KEYS[option])}
                    </option>
                  ))}
                </select>
              </label>
              <label className="onboarding-field">
                <span>{t(locale, "onboarding.modelLabel")}</span>
                <input
                  className="control onboarding-input"
                  value={model}
                  disabled={provider === "none"}
                  onChange={(event) => {
                    setProviderTouched(true);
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
          ) : null}

          <div className="onboarding-actions">
            {activeStep !== "profile" ? (
              <button
                type="button"
                className="control"
                onClick={() => void handleBack()}
                disabled={busy !== null}
              >
                {t(locale, "onboarding.back")}
              </button>
            ) : null}
            <button
              type="button"
              className="control"
              onClick={() => void handleSkip(activeStep)}
              aria-busy={busy === "skip" ? "true" : undefined}
              disabled={busy !== null}
            >
              {t(locale, "onboarding.skipStep")}
            </button>
            <button
              type="button"
              className="control"
              onClick={() => void handleSkipAll()}
              aria-busy={busy === "skipAll" ? "true" : undefined}
              disabled={busy !== null}
            >
              {t(locale, "onboarding.skipAll")}
            </button>
            {activeStep === "ai" ? (
              <button
                type="button"
                className="control onboarding-primary"
                onClick={() => void finish()}
                aria-busy={busy === "finish" ? "true" : undefined}
                disabled={busy !== null}
              >
                {busy === "finish"
                  ? t(locale, "onboarding.finishing")
                  : t(locale, "onboarding.finish")}
              </button>
            ) : (
              <button
                type="button"
                className="control onboarding-primary"
                onClick={() => void handleContinue()}
                disabled={busy !== null}
              >
                {t(locale, "onboarding.next")}
              </button>
            )}
          </div>
        </section>
      ) : null}
    </AppShell>
  );
}
