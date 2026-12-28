"use client";

import { jobsCopy } from "@/lib/job-controls-copy";
import { Checkbox } from "@/components/ui/checkbox";
import { useEffect, useState } from "react";
import Link from "next/link";
import {
  CircleAlert,
  ContactRound,
  Fingerprint,
  LogOut,
  MessageSquareText,
  Send,
  Settings2,
  SlidersHorizontal,
  UserRound,
  Download,
  ExternalLink,
  Lock,
  RefreshCw,
  ShieldCheck,
  Trash2,
  TriangleAlert,
} from "lucide-react";

import laneCopy from "@/messages/lanes/account.json";

import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { AppShell } from "@/components/app-shell";
import { ExperienceSwitch } from "@/components/experience-switch";
import { SectionLinks } from "@/components/ui/section-links";
import { experienceCopy, experienceGroupLabel } from "@/lib/experience";
import { useExperience } from "@/lib/use-experience";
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
import { Textarea } from "@/components/ui/textarea";
import { formatDate, localePath, type Locale, type MessageValues } from "@/i18n";
import { useAccount } from "@/lib/account";
import { API_BASE } from "@/lib/api-base";
import { listJobs, type JobPostingDTO } from "@/lib/jobs-api";

const CONFIRMATION = "DELETE MY DATA";
const UUID = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;
const SECTION_KEYS = [
  "profile",
  "settings",
  "scores",
  "job_states",
  "job_events",
  "notifications",
  "discovery_runs",
  "discovery_events",
  "feedback",
  "sessions",
] as const;

type LaneKey = keyof (typeof laneCopy)["en"];
type DeletionResult = {
  deleted: Record<string, number>;
  retained: Record<string, string>;
  files_removed: boolean;
};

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

  constructor(status: number) {
    super(`request failed with ${status}`);
    this.status = status;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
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
    throw new ApiError(response.status);
  }
  return body;
}

function dashboardHref(locale: Locale, path: string): string {
  return localePath(locale, path);
}

function dateLabel(locale: Locale, iso: string): string {
  return formatDate(locale, new Date(iso), { dateStyle: "medium", timeStyle: "short" });
}

/* ------------------------------------------------------------ data export */

function sectionsFrom(value: unknown): Record<string, number> | null {
  if (!isRecord(value) || !isRecord(value.meta) || !isRecord(value.meta.sections)) {
    return null;
  }
  const sections: Record<string, number> = {};
  for (const key of SECTION_KEYS) {
    const entry = value.meta.sections[key];
    if (typeof entry === "number") {
      sections[key] = entry;
    }
  }
  return sections;
}

function ExportSection({ locale }: { locale: Locale }) {
  const [state, setState] = useState<"idle" | "exporting" | "ready" | "error">("idle");
  const [sections, setSections] = useState<Record<string, number> | null>(null);

  const run = async () => {
    setState("exporting");
    setSections(null);
    try {
      const body = await fetchJson("/privacy/export");
      const parsed = sectionsFrom(body);
      if (!parsed) {
        throw new Error("malformed export");
      }
      setSections(parsed);
      setState("ready");
      // Offer the exact bytes the server built; the summary above stays readable.
      if (
        typeof URL !== "undefined" &&
        typeof URL.createObjectURL === "function" &&
        typeof document !== "undefined"
      ) {
        const blob = new Blob([JSON.stringify(body, null, 2)], {
          type: "application/json",
        });
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement("a");
        anchor.href = url;
        anchor.download = `hireex-export-${new Date().toISOString().slice(0, 10)}.json`;
        anchor.click();
        URL.revokeObjectURL(url);
      }
    } catch {
      setState("error");
    }
  };

  return (
    <Card id="privacy-export" tabIndex={-1} data-testid="privacy-export">
      <CardHeader>
        <CardTitle>
          <h2 className="text-base font-semibold">{tc(locale, "privacy.exportTitle")}</h2>
        </CardTitle>
        <CardDescription>{tc(locale, "privacy.exportBody")}</CardDescription>
      </CardHeader>
      <CardContent className="grid gap-3">
        {state === "ready" && sections ? (
          <div className="grid gap-1.5 rounded-lg border p-3 text-sm" role="status" data-testid="privacy-export-result">
            <p className="flex items-center gap-1.5 font-medium">
              <ShieldCheck className="size-4" aria-hidden />
              {tc(locale, "privacy.exportSecretsNo")}
            </p>
            <ul className="grid list-none gap-1 p-0 text-xs text-muted-foreground sm:grid-cols-2">
              {SECTION_KEYS.filter((key) => sections[key] !== undefined).map((key) => (
                <li key={key}>
                  {tc(locale, `privacy.section.${key}` as LaneKey)}: {sections[key]}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {state === "error" ? (
          <p className="flex items-center gap-1.5 text-sm text-destructive" role="alert" data-testid="privacy-export-error">
            <CircleAlert className="size-4" aria-hidden />
            {tc(locale, "privacy.exportFailed")}
          </p>
        ) : null}
      </CardContent>
      <CardFooter>
        <Button
          className="min-h-11 sm:min-h-8"
          aria-busy={state === "exporting"}
          disabled={state === "exporting"}
          onClick={() => void run()}
        >
          <Download aria-hidden />
          {state === "exporting"
            ? tc(locale, "privacy.exporting")
            : tc(locale, "privacy.exportAction")}
        </Button>
      </CardFooter>
    </Card>
  );
}

/* ---------------------------------------------------------- account delete */

function DeletionSection({ locale }: { locale: Locale }) {
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [mismatch, setMismatch] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [failed, setFailed] = useState(false);
  const [result, setResult] = useState<DeletionResult | null>(null);

  const close = () => {
    setOpen(false);
    setTyped("");
    setMismatch(false);
    setFailed(false);
  };

  const submit = async () => {
    if (typed !== CONFIRMATION) {
      setMismatch(true);
      return;
    }
    setMismatch(false);
    setFailed(false);
    setDeleting(true);
    try {
      const body = await fetchJson("/privacy/account", {
        method: "DELETE",
        body: JSON.stringify({ confirm: typed }),
      });
      const deleted = isRecord(body) && isRecord(body.deleted) ? body.deleted : {};
      const retained = isRecord(body) && isRecord(body.retained) ? body.retained : {};
      const counts: Record<string, number> = {};
      for (const [key, value] of Object.entries(deleted)) {
        if (typeof value === "number") {
          counts[key] = value;
        }
      }
      const kept: Record<string, string> = {};
      for (const [key, value] of Object.entries(retained)) {
        if (typeof value === "string") {
          kept[key] = value;
        }
      }
      setResult({
        deleted: counts,
        retained: kept,
        files_removed: isRecord(body) && body.files_removed === true,
      });
      close();
    } catch {
      setFailed(true);
    } finally {
      setDeleting(false);
    }
  };

  if (result) {
    const total = Object.values(result.deleted).reduce((sum, value) => sum + value, 0);
    const kept = Object.entries(result.retained)
      .map(([key, value]) => `${key}: ${value}`)
      .join(", ");
    return (
      <Card id="privacy-delete" tabIndex={-1} data-testid="privacy-deleted" role="status">
        <CardHeader>
          <CardTitle>
            <h2 className="text-base font-semibold">{tc(locale, "privacy.deletedTitle")}</h2>
          </CardTitle>
          <CardDescription>
            {tc(locale, "privacy.deletedBody", {
              count: total,
              files: result.files_removed
                ? tc(locale, "privacy.deletedFilesYes")
                : tc(locale, "privacy.deletedFilesNo"),
              retained: kept || tc(locale, "privacy.deletedNothingRetained"),
            })}
          </CardDescription>
        </CardHeader>
      </Card>
    );
  }

  return (
    <Card className="border-destructive/40" id="privacy-delete" tabIndex={-1} data-testid="privacy-delete">
      <CardHeader>
        <CardTitle>
          <h2 className="flex items-center gap-2 text-base font-semibold">
            <TriangleAlert className="size-4 text-destructive" aria-hidden />
            {tc(locale, "privacy.deleteTitle")}
          </h2>
        </CardTitle>
        <CardDescription>{tc(locale, "privacy.deleteBody")}</CardDescription>
      </CardHeader>
      <CardContent>
        {failed ? (
          <p className="flex items-center gap-1.5 text-sm text-destructive" role="alert" data-testid="privacy-delete-error">
            <CircleAlert className="size-4" aria-hidden />
            {tc(locale, "privacy.deleteFailed")}
          </p>
        ) : null}
      </CardContent>
      <CardFooter>
        <Button
          variant="destructive"
          className="min-h-11 sm:min-h-8"
          onClick={() => setOpen(true)}
        >
          <Trash2 aria-hidden />
          {tc(locale, "privacy.deleteAction")}
        </Button>
      </CardFooter>

      <Dialog open={open} onOpenChange={(next) => (next ? setOpen(true) : close())}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{tc(locale, "privacy.deleteDialogTitle")}</DialogTitle>
            <DialogDescription>{tc(locale, "privacy.deleteDialogBody")}</DialogDescription>
          </DialogHeader>
          <div className="grid gap-1.5">
            <Label htmlFor="privacy-delete-confirm">{tc(locale, "privacy.deleteConfirmLabel")}</Label>
            <Input
              id="privacy-delete-confirm"
              value={typed}
              autoComplete="off"
              spellCheck={false}
              onChange={(event) => {
                setTyped(event.target.value);
                setMismatch(false);
              }}
            />
            {mismatch ? (
              <p className="text-sm text-destructive" role="alert" data-testid="privacy-delete-mismatch">
                {tc(locale, "privacy.deleteMismatch")}
              </p>
            ) : null}
          </div>
          <DialogFooter>
            <Button variant="outline" className="min-h-11" onClick={close}>
              {tc(locale, "privacy.deleteCancel")}
            </Button>
            <Button
              variant="destructive"
              className="min-h-11"
              aria-busy={deleting}
              disabled={deleting}
              onClick={() => void submit()}
            >
              <Trash2 aria-hidden />
              {deleting
                ? tc(locale, "privacy.deleting")
                : tc(locale, "privacy.deleteConfirmButton")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  );
}

/* ----------------------------------------------------------------- feedback */

function FeedbackSection({ locale }: { locale: Locale }) {
  const [postingId, setPostingId] = useState("");
  const [jobs, setJobs] = useState<JobPostingDTO[]>([]);
  const [jobsState, setJobsState] = useState<"loading" | "ready" | "empty" | "error">("loading");
  const [jobsQuery, setJobsQuery] = useState("");
  const [jobsOpen, setJobsOpen] = useState(false);
  const [activeJob, setActiveJob] = useState(-1);
  const picker = jobsCopy(locale);
  function selectJob(id: string) {
    setPostingId(id);
    setJobsQuery("");
    setJobsOpen(false);
    setActiveJob(-1);
  }
  useEffect(() => {
    if (jobsOpen && activeJob >= 0) {
      document.getElementById(`recent-job-${activeJob}`)?.scrollIntoView?.({ block: "nearest" });
    }
  }, [activeJob, jobsOpen]);
  const [manualEntry, setManualEntry] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    listJobs(
      { page: 1, page_size: 20, sort: "recent", direction: "desc" },
      { signal: controller.signal },
    )
      .then((page) => {
        if (cancelled) {
          return;
        }
        setJobs(page.items);
        setJobsState(page.items.length === 0 ? "empty" : "ready");
      })
      .catch(() => {
        if (!cancelled) {
          setJobsState("error");
        }
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, []);

  const selectedJob = jobs.find((job) => job.id === postingId) ?? null;
  const filteredJobs = jobsQuery.trim() === ""
    ? jobs
    : jobs.filter((job) =>
        `${job.title} ${job.company}`.toLowerCase().includes(jobsQuery.trim().toLowerCase()),
      );
  const [verdict, setVerdict] = useState<"fit" | "not_fit">("not_fit");
  const [reason, setReason] = useState("");
  const [sending, setSending] = useState(false);
  const [existing, setExisting] = useState<number | null>(null);
  const [existingError, setExistingError] = useState(false);
  const [outcome, setOutcome] = useState<
    | { kind: "saved"; total: number; limit: number }
    | { kind: "full"; total: number; limit: number }
    | { kind: "invalid" }
    | { kind: "notFound" }
    | { kind: "failed" }
    | null
  >(null);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    fetchJson("/privacy/feedback", { signal: controller.signal })
      .then((body) => {
        if (cancelled) {
          return;
        }
        if (!Array.isArray(body)) {
          setExistingError(true);
          return;
        }
        setExisting(body.length);
      })
      .catch(() => {
        if (!cancelled) {
          setExistingError(true);
        }
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, []);

  const submit = async () => {
    if (!UUID.test(postingId.trim())) {
      setOutcome({ kind: "invalid" });
      return;
    }
    setOutcome(null);
    setSending(true);
    try {
      const body = await fetchJson("/privacy/feedback", {
        method: "POST",
        body: JSON.stringify({
          posting_id: postingId.trim(),
          verdict,
          reason: reason.trim() === "" ? null : reason.trim(),
        }),
      });
      const stored = isRecord(body) && body.stored === true;
      const total = isRecord(body) && typeof body.total === "number" ? body.total : 0;
      const limit = isRecord(body) && typeof body.limit === "number" ? body.limit : 500;
      setOutcome({ kind: stored ? "saved" : "full", total, limit });
      setExisting(total);
      setPostingId("");
      setReason("");
      setJobsQuery("");
      setManualEntry(false);
    } catch (error) {
      setOutcome({
        kind: error instanceof ApiError && error.status === 404 ? "notFound" : "failed",
      });
    } finally {
      setSending(false);
    }
  };

  return (
    <Card id="privacy-feedback" tabIndex={-1} data-testid="privacy-feedback">
      <CardHeader>
        <CardTitle>
          <h2 className="text-base font-semibold">{tc(locale, "privacy.feedbackTitle")}</h2>
        </CardTitle>
        <CardDescription>{tc(locale, "privacy.feedbackBody")}</CardDescription>
      </CardHeader>
      <CardContent className="grid gap-4">
        <form
          className="grid gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="grid gap-1.5">
              <Label htmlFor={manualEntry ? "privacy-feedback-posting" : "privacy-feedback-job"}>
                {manualEntry ? tc(locale, "privacy.feedbackPosting") : picker.recent}
              </Label>
              {manualEntry ? (
                <Input
                  id="privacy-feedback-posting"
                  dir="ltr"
                  value={postingId}
                  className="min-h-11 font-mono text-xs sm:min-h-8"
                  placeholder="00000000-0000-0000-0000-000000000000"
                  aria-label={tc(locale, "privacy.feedbackPosting")}
                  onChange={(event) => setPostingId(event.target.value)}
                />
              ) : (
                <div className="relative grid gap-1.5">
                  <Input
                    id="privacy-feedback-job"
                    role="combobox"
                    aria-expanded={jobsOpen}
                    aria-autocomplete="list"
                    aria-controls={jobsOpen ? "recent-job-options" : undefined}
                    aria-activedescendant={jobsOpen && filteredJobs[activeJob] ? `recent-job-${activeJob}` : undefined}
                    value={selectedJob ? `${selectedJob.title} — ${selectedJob.company}` : jobsQuery}
                    placeholder={picker.search}
                    autoComplete="off"
                    onFocus={() => setJobsOpen(true)}
                    onClick={() => setJobsOpen(true)}
                    onBlur={() => { setJobsOpen(false); setActiveJob(-1); }}
                    onChange={(event) => {
                      setJobsQuery(event.target.value);
                      setPostingId("");
                      setActiveJob(-1);
                      setJobsOpen(true);
                    }}
                    onKeyDown={(event) => {
                      if (event.nativeEvent.isComposing) return;
                      if (event.key === "Escape" && jobsOpen) {
                        event.preventDefault();
                        setJobsOpen(false);
                        setActiveJob(-1);
                      } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                        event.preventDefault();
                        setJobsOpen(true);
                        const count = filteredJobs.length;
                        if (count) setActiveJob((index) => event.key === "ArrowDown"
                          ? (index + 1) % count : index < 1 ? count - 1 : index - 1);
                      } else if (event.key === "Enter" && jobsOpen) {
                        event.preventDefault();
                        if (filteredJobs[activeJob]) selectJob(filteredJobs[activeJob].id);
                      }
                    }}
                  />
                  {jobsOpen ? (
                    <div className="absolute top-full z-10 mt-1 max-h-64 w-full overflow-y-auto rounded-md border bg-popover p-1 text-popover-foreground shadow-md">
                      {jobsState === "loading" ? (
                        <p role="status" className="px-2 py-1.5 text-sm text-muted-foreground">{picker.loading}</p>
                      ) : null}
                      {jobsState === "empty" ? (
                        <p data-testid="privacy-feedback-jobs-empty" className="px-2 py-1.5 text-sm text-muted-foreground">{picker.empty}</p>
                      ) : null}
                      {jobsState === "error" ? (
                        <p data-testid="privacy-feedback-jobs-error" role="alert" className="px-2 py-1.5 text-sm text-destructive">{picker.loadError}</p>
                      ) : null}
                      {jobsState === "ready" && filteredJobs.length === 0 ? (
                        <p className="px-2 py-1.5 text-sm text-muted-foreground">{picker.noMatch}</p>
                      ) : null}
                      <div role="listbox" id="recent-job-options" aria-label={picker.recent}>
                        {filteredJobs.map((job, index) => (
                          <Button
                            key={job.id}
                            id={`recent-job-${index}`}
                            variant="ghost"
                            type="button"
                            tabIndex={-1}
                            role="option"
                            aria-selected={postingId === job.id}
                            className={`block h-auto min-h-11 w-full whitespace-normal px-2 py-1.5 text-start text-sm ${activeJob === index ? "bg-accent text-accent-foreground" : ""}`}
                            onMouseDown={(event) => event.preventDefault()}
                            onClick={() => selectJob(job.id)}
                          >
                            <span className="block font-medium">{job.title}</span>
                            <span className="block text-xs text-muted-foreground">{job.company}</span>
                          </Button>
                        ))}
                      </div>
                    </div>
                  ) : null}
                </div>
              )}
              <label className="flex items-center gap-2 text-xs text-muted-foreground">
                <Checkbox
                  checked={manualEntry}
                  onCheckedChange={(checked) => {
                    setManualEntry(checked === true);
                    setJobsOpen(false);
                    setActiveJob(-1);
                    setPostingId("");
                    setJobsQuery("");
                  }}
                />
                {picker.manual}
              </label>
              {selectedJob ? (
                <p className="text-xs text-muted-foreground" data-testid="privacy-feedback-selected">
                  {picker.selected}: {selectedJob.title} — {selectedJob.company} (<bdi dir="ltr">{selectedJob.id}</bdi>)
                </p>
              ) : null}
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="privacy-feedback-verdict">{tc(locale, "privacy.feedbackVerdict")}</Label>
              <Select
                value={verdict}
                onValueChange={(value) => setVerdict(value === "fit" ? "fit" : "not_fit")}
              >
                <SelectTrigger
                  id="privacy-feedback-verdict"
                  className="w-full min-h-11 sm:min-h-8"
                  aria-label={tc(locale, "privacy.feedbackVerdict")}
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="fit">{tc(locale, "privacy.feedbackFit")}</SelectItem>
                  <SelectItem value="not_fit">{tc(locale, "privacy.feedbackNotFit")}</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="privacy-feedback-reason">{tc(locale, "privacy.feedbackReason")}</Label>
            <Textarea
              id="privacy-feedback-reason"
              value={reason}
              maxLength={1000}
              rows={3}
              onChange={(event) => setReason(event.target.value)}
            />
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <Button type="submit" className="min-h-11 sm:min-h-8" aria-busy={sending} disabled={sending}>
              <Send aria-hidden />
              {sending
                ? tc(locale, "privacy.feedbackSending")
                : tc(locale, "privacy.feedbackSubmit")}
            </Button>
            {existing !== null ? (
              <span className="text-xs text-muted-foreground" data-testid="privacy-feedback-count">
                {existing === 0
                  ? tc(locale, "privacy.feedbackNone")
                  : tc(locale, "privacy.feedbackExisting", { count: existing })}
              </span>
            ) : null}
            {existingError ? (
              <span className="text-xs text-muted-foreground">
                {tc(locale, "privacy.feedbackFailed")}
              </span>
            ) : null}
          </div>
        </form>

        {outcome?.kind === "saved" ? (
          <p className="text-sm" role="status" data-testid="privacy-feedback-outcome">
            {tc(locale, "privacy.feedbackSaved", { total: outcome.total, limit: outcome.limit })}
          </p>
        ) : null}
        {outcome?.kind === "full" ? (
          <p className="text-sm" role="status" data-testid="privacy-feedback-outcome">
            {tc(locale, "privacy.feedbackFull")}
          </p>
        ) : null}
        {outcome?.kind === "invalid" ? (
          <p className="text-sm text-destructive" role="alert" data-testid="privacy-feedback-error">
            {tc(locale, "privacy.feedbackInvalid")}
          </p>
        ) : null}
        {outcome?.kind === "notFound" ? (
          <p className="text-sm text-destructive" role="alert" data-testid="privacy-feedback-error">
            {tc(locale, "privacy.feedbackNotFound")}
          </p>
        ) : null}
        {outcome?.kind === "failed" ? (
          <p className="text-sm text-destructive" role="alert" data-testid="privacy-feedback-error">
            {tc(locale, "privacy.feedbackFailed")}
          </p>
        ) : null}
      </CardContent>
    </Card>
  );
}

/* --------------------------------------------------------------- privacy page */

/**
 * The only unattended path to a remote model is a ":free" OpenRouter model,
 * so the question is shown only when one is selected. The server forgets the
 * answer when the provider or model changes.
 */
function BackgroundScoringSection({ locale }: { locale: Locale }) {
  const [target, setTarget] = useState<{
    provider: "own_key";
    model: string;
    updated_at: string | null;
  } | null>(null);
  const [consent, setConsent] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<"privacy.backgroundError" | "privacy.backgroundChanged" | null>(
    null,
  );

  const apply = (body: unknown) => {
    if (
      isRecord(body) &&
      body.provider === "own_key" &&
      typeof body.model === "string" &&
      body.model.endsWith(":free") &&
      (typeof body.updated_at === "string" || body.updated_at === null)
    ) {
      setTarget({ provider: body.provider, model: body.model, updated_at: body.updated_at });
      setConsent(body.background_consent === true);
    } else {
      setTarget(null);
      setConsent(false);
    }
  };

  useEffect(() => {
    let active = true;
    fetchJson("/llm/settings")
      .then((body) => {
        if (active) apply(body);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  if (target === null && error === null) return null;

  const change = async (next: boolean) => {
    setSaving(true);
    setError(null);
    try {
      apply(
        await fetchJson("/llm/settings", {
          method: "PUT",
          body: JSON.stringify({
            background_consent: next,
            ...(next ? { background_consent_for: target } : {}),
          }),
        }),
      );
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 409) {
        setError("privacy.backgroundChanged");
        // Refresh the displayed model only. The user must choose again.
        apply(await fetchJson("/llm/settings").catch(() => null));
      } else {
        setError("privacy.backgroundError");
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card id="privacy-background" tabIndex={-1} data-testid="privacy-background">
      <CardHeader>
        <CardTitle>
          <h2 className="text-base font-semibold">{tc(locale, "privacy.backgroundTitle")}</h2>
        </CardTitle>
        <CardDescription>{tc(locale, "privacy.backgroundWarning")}</CardDescription>
      </CardHeader>
      <CardContent className="grid gap-2">
        {target ? (
          <Label className="flex items-center gap-2">
            <Checkbox
              checked={consent}
              disabled={saving}
              onCheckedChange={(value) => void change(value === true)}
            />
            {tc(locale, "privacy.backgroundLabel", { model: target.model })}
          </Label>
        ) : null}
        {error ? (
          <p className="text-sm text-destructive" role="alert">
            {tc(locale, error)}
          </p>
        ) : null}
      </CardContent>
    </Card>
  );
}

export function PrivacyPage({ locale }: { locale: Locale }) {
  const account = useAccount();

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={dashboardHref(locale, "/data")}
    >
      <div className="hx-account grid w-full max-w-5xl gap-6" data-testid="privacy-page">
        <header className="grid gap-2">
          <h1 className="text-2xl font-semibold tracking-tight">
            <Lock className="me-2 inline size-5" aria-hidden />
            {tc(locale, "privacy.title")}
          </h1>
          <p className="max-w-prose text-sm text-muted-foreground">{tc(locale, "privacy.lede")}</p>
        </header>

        <SectionLinks
          label={tc(locale, "privacy.title")}
          links={[
            { id: "privacy-export", label: tc(locale, "privacy.exportTitle"), icon: Download },
            { id: "privacy-disclosure", label: tc(locale, "privacy.disclosureTitle"), icon: ShieldCheck },
            { id: "privacy-feedback", label: tc(locale, "privacy.feedbackTitle"), icon: MessageSquareText },
            { id: "privacy-delete", label: tc(locale, "privacy.deleteTitle"), icon: Trash2 },
          ]}
        />

        <ExportSection locale={locale} />

        <Card id="privacy-disclosure" tabIndex={-1} data-testid="privacy-disclosure">
          <CardHeader>
            <CardTitle>
              <h2 className="text-base font-semibold">{tc(locale, "privacy.disclosureTitle")}</h2>
            </CardTitle>
          </CardHeader>
          <CardContent className="grid gap-3">
            <p className="max-w-prose text-sm text-muted-foreground">
              {tc(locale, "privacy.disclosureBody")}
            </p>
            <Link
              href={localePath(locale, "/legal/privacy")}
              className="inline-flex w-fit items-center gap-1 text-sm underline underline-offset-2"
            >
              <ExternalLink className="size-3" aria-hidden />
              {tc(locale, "privacy.policyLink")}
            </Link>
          </CardContent>
        </Card>

        <BackgroundScoringSection locale={locale} />

        <FeedbackSection locale={locale} />

        <DeletionSection locale={locale} />

        <Card>
          <CardHeader>
            <CardTitle>
              <h2 className="text-base font-semibold">{tc(locale, "privacy.linksTitle")}</h2>
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-wrap gap-3">
            <Button asChild variant="outline" className="min-h-11 sm:min-h-8">
              <Link href={localePath(locale, "/settings")}><Settings2 aria-hidden /> {tc(locale, "privacy.linkSettings")}</Link>
            </Button>
            <Button asChild variant="outline" className="min-h-11 sm:min-h-8">
              <Link href={localePath(locale, "/account")}><UserRound aria-hidden /> {tc(locale, "privacy.linkAccount")}</Link>
            </Button>
          </CardContent>
        </Card>
      </div>
    </AppShell>
  );
}

/* --------------------------------------------------------------- account page */

type AccountView = {
  id: string;
  role: "owner" | "member";
  auth_mode: "local" | "authenticated";
  created_at: string;
};

type ProfileView = {
  full_name: string | null;
  headline: string | null;
};

function parseAccount(value: unknown): AccountView | null {
  if (
    !isRecord(value) ||
    typeof value.id !== "string" ||
    (value.role !== "owner" && value.role !== "member") ||
    (value.auth_mode !== "local" && value.auth_mode !== "authenticated") ||
    typeof value.created_at !== "string"
  ) {
    return null;
  }
  return {
    id: value.id,
    role: value.role,
    auth_mode: value.auth_mode,
    created_at: value.created_at,
  };
}

function timezoneLabel(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

export function AccountPage({ locale }: { locale: Locale }) {
  const account = useAccount();
  const experience = useExperience();
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [reloadToken, setReloadToken] = useState(0);
  const [view, setView] = useState<AccountView | null>(null);
  const [profile, setProfile] = useState<ProfileView | null>(null);
  const [profileMissing, setProfileMissing] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    Promise.all([
      fetchJson("/account", { signal: controller.signal }),
      fetchJson("/settings/profile", { signal: controller.signal }).catch(() => null),
    ])
      .then(([accountBody, profileBody]) => {
        if (cancelled) {
          return;
        }
        const parsed = parseAccount(accountBody);
        if (!parsed) {
          setStatus("error");
          return;
        }
        setView(parsed);
        if (isRecord(profileBody) && isRecord(profileBody.profile)) {
          setProfile({
            full_name:
              typeof profileBody.profile.full_name === "string"
                ? profileBody.profile.full_name
                : null,
            headline:
              typeof profileBody.profile.headline === "string"
                ? profileBody.profile.headline
                : null,
          });
        } else {
          setProfile(null);
          setProfileMissing(true);
        }
        setStatus("ready");
      })
      .catch(() => {
        if (!cancelled) {
          setStatus("error");
        }
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [reloadToken]);

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={dashboardHref(locale, "/account")}
    >
      <div className="hx-account grid w-full max-w-5xl gap-6" data-testid="account-page">
        <header className="grid gap-2">
          <div className="flex items-center gap-4">
            <Avatar className="size-16" aria-hidden="true">
              <AvatarFallback className="bg-primary/10 text-xl font-semibold">
                {(profile?.full_name ?? "?").trim().charAt(0).toUpperCase()}
              </AvatarFallback>
            </Avatar>
            <div className="grid gap-1">
              {profile?.full_name?.trim() ? (
                <p className="text-sm text-muted-foreground">{tc(locale, "accountPage.title")}</p>
              ) : null}
              <h1 className="text-2xl font-semibold tracking-tight">{profile?.full_name?.trim() || tc(locale, "accountPage.title")}</h1>
              {profile?.headline ? (
                <p className="text-sm text-muted-foreground">{profile.headline}</p>
              ) : null}
            </div>
          </div>
          <p className="max-w-prose text-sm text-muted-foreground">{tc(locale, "accountPage.lede")}</p>
        </header>

        {status === "loading" ? (
          <div className="grid gap-3" role="status" aria-busy="true">
            <span className="sr-only">{tc(locale, "accountPage.loading")}</span>
            <Skeleton className="h-32 w-full" />
          </div>
        ) : null}

        {status === "error" ? (
          <Card role="alert" data-testid="account-error">
            <CardHeader>
              <CardTitle>{tc(locale, "accountPage.error")}</CardTitle>
            </CardHeader>
            <CardFooter>
              <Button
                className="min-h-11 sm:min-h-8"
                onClick={() => setReloadToken((token) => token + 1)}
              >
                <RefreshCw aria-hidden />
                {tc(locale, "notifications.retry")}
              </Button>
            </CardFooter>
          </Card>
        ) : null}

        {status === "ready" && view ? (
          <>
            <SectionLinks
              label={tc(locale, "accountPage.title")}
              links={[
                { id: "account-profile", label: tc(locale, "accountPage.profileTitle"), icon: ContactRound },
                { id: "account-identity", label: tc(locale, "accountPage.identityTitle"), icon: Fingerprint },
                { id: "account-experience", label: experienceGroupLabel(locale), icon: SlidersHorizontal },
              ]}
            />
            <Card id="account-profile" tabIndex={-1} data-testid="account-profile">
              <CardHeader>
                <CardTitle>
                  <h2 className="text-base font-semibold">{tc(locale, "accountPage.profileTitle")}</h2>
                </CardTitle>
              </CardHeader>
              <CardContent className="grid gap-3 text-sm">
                {profileMissing ? (
                  <p className="text-muted-foreground">{tc(locale, "accountPage.profileError")}</p>
                ) : (
                  <>
                    <div className="grid gap-0.5">
                      <span className="text-xs text-muted-foreground">{tc(locale, "accountPage.name")}</span>
                      <span>{profile?.full_name || tc(locale, "accountPage.noName")}</span>
                    </div>
                    <div className="grid gap-0.5">
                      <span className="text-xs text-muted-foreground">{tc(locale, "accountPage.headline")}</span>
                      <span>{profile?.headline || tc(locale, "accountPage.noHeadline")}</span>
                    </div>
                  </>
                )}
              </CardContent>
              <CardFooter>
                <Button asChild variant="outline" className="min-h-11 sm:min-h-8">
                  <Link href={localePath(locale, "/settings")}>
                    <Settings2 aria-hidden /> {tc(locale, "accountPage.linkSettings")}
                  </Link>
                </Button>
              </CardFooter>
            </Card>

            <Card id="account-identity" tabIndex={-1} data-testid="account-identity">
              <CardHeader>
                <CardTitle>
                  <h2 className="text-base font-semibold">{tc(locale, "accountPage.identityTitle")}</h2>
                </CardTitle>
              </CardHeader>
              <CardContent>
                <dl className="grid gap-3 text-sm sm:grid-cols-2">
                  <div className="grid gap-0.5">
                    <dt className="text-xs text-muted-foreground">{tc(locale, "accountPage.id")}</dt>
                    <dd className="font-mono text-xs">{view.id}</dd>
                  </div>
                  <div className="grid gap-0.5">
                    <dt className="text-xs text-muted-foreground">{tc(locale, "accountPage.role")}</dt>
                    <dd>
                      <Badge variant="secondary">
                        {tc(locale, `accountPage.role.${view.role}` as LaneKey)}
                      </Badge>
                    </dd>
                  </div>
                  <div className="grid gap-0.5">
                    <dt className="text-xs text-muted-foreground">{tc(locale, "accountPage.auth")}</dt>
                    <dd>{tc(locale, `accountPage.auth.${view.auth_mode}` as LaneKey)}</dd>
                  </div>
                  <div className="grid gap-0.5">
                    <dt className="text-xs text-muted-foreground">{tc(locale, "accountPage.plan")}</dt>
                    <dd>{tc(locale, "accountPage.plan.selfHosted")}</dd>
                  </div>
                  <div className="grid gap-0.5">
                    <dt className="text-xs text-muted-foreground">{tc(locale, "accountPage.language")}</dt>
                    <dd>{locale}</dd>
                  </div>
                  <div className="grid gap-0.5">
                    <dt className="text-xs text-muted-foreground">{tc(locale, "accountPage.timezone")}</dt>
                    <dd>{timezoneLabel()}</dd>
                  </div>
                  <div className="grid gap-0.5">
                    <dt className="text-xs text-muted-foreground">{tc(locale, "accountPage.created")}</dt>
                    <dd>
                      <time dateTime={view.created_at}>{dateLabel(locale, view.created_at)}</time>
                    </dd>
                  </div>
                </dl>
              </CardContent>
              <CardFooter className="flex flex-wrap items-start gap-3">
                <Button
                  variant="outline"
                  className="min-h-11 sm:min-h-8"
                  disabled
                  aria-describedby="account-signout-unavailable"
                  title={tc(locale, "accountPage.signOutUnavailable")}
                >
                  <LogOut aria-hidden /> {tc(locale, "accountPage.signOut")}
                </Button>
                <p
                  id="account-signout-unavailable"
                  className="max-w-sm text-xs text-muted-foreground"
                  data-testid="account-signout-note"
                >
                  {tc(locale, "accountPage.signOutUnavailable")}
                </p>
              </CardFooter>
            </Card>

            <section id="account-experience" tabIndex={-1} data-testid="account-experience" className="grid gap-3">
              <ExperienceSwitch value={experience.mode} onChange={(mode) => void experience.setExperienceMode(mode)} locale={locale} disabled={experience.status === "loading"} />
              {experience.isError ? (
                <p role="alert" className="text-sm text-destructive">
                  {experienceCopy(locale, "experience.sync.error")}
                </p>
              ) : null}
            </section>

            <Card>
              <CardHeader>
                <CardTitle>
                  <h2 className="text-base font-semibold">{tc(locale, "accountPage.linksTitle")}</h2>
                </CardTitle>
              </CardHeader>
              <CardContent className="flex flex-wrap gap-3">
                <Button asChild variant="outline" className="min-h-11 sm:min-h-8">
                  <Link href={localePath(locale, "/settings")}>
                    <Settings2 aria-hidden /> {tc(locale, "accountPage.linkSettings")}
                  </Link>
                </Button>
                <Button asChild variant="outline" className="min-h-11 sm:min-h-8">
                  <Link href={localePath(locale, "/data")}><Lock aria-hidden /> {tc(locale, "accountPage.linkData")}</Link>
                </Button>
              </CardContent>
            </Card>
          </>
        ) : null}
      </div>
    </AppShell>
  );
}
