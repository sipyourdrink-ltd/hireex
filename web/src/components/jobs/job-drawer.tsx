"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Archive,
  Ban,
  CheckCircle2,
  Copy,
  ExternalLink,
  ShieldBan,
  Star,
  Trophy,
  Users,
  X,
  XCircle,
} from "lucide-react";
import { useEffect } from "react";
import { toast } from "sonner";

import { ScoreBadge } from "@/components/jobs/score-badge";
import { ScoreBreakdown } from "@/components/jobs/score-breakdown";
import { SimilarJobs } from "@/components/jobs/similar-jobs";
import {
  Accordion,
  AccordionContent,
  AccordionItem,
  AccordionTrigger,
} from "@/components/ui/accordion";
import { Button, buttonVariants } from "@/components/ui/button";
import { ResizableDrawer } from "@/components/ui/resizable-drawer";
import {
  archiveJob,
  blacklistCompany,
  markAction,
  unarchiveJob,
  type Job,
  type JobAction,
} from "@/lib/api";
import { cn } from "@/lib/utils";

interface JobDrawerProps {
  job: Job | null;
  onClose: () => void;
  /** Invoked when the user clicks the "Also posted — see #N" link
   *  inside the drawer. Parent owns the URL/drawer swap so this
   *  component can stay dumb about routing. No-op when omitted. */
  onOpenDup?: (id: number) => void;
  /** Visible (already-fetched) jobs list. Powers ←/→ navigation and
   *  the Similar jobs panel. Defaults to empty when omitted. */
  visibleJobs?: Job[];
  /** Callback to open a neighbouring job. Invoked by keyboard nav
   *  (←/→) and the Similar jobs "View" links. */
  onNavigate?: (job: Job) => void;
}

function isLinkedInUrl(url: string | null | undefined): boolean {
  if (!url) return false;
  try {
    return new URL(url).hostname.endsWith("linkedin.com");
  } catch {
    return false;
  }
}

function buildJDText(job: Job): string {
  const lines: string[] = [
    `${job.role_title} — ${job.company_title}`,
  ];
  if (job.role_location || job.work_type) {
    lines.push(
      [job.role_location, job.work_type].filter(Boolean).join(" · "),
    );
  }
  if (job.salary) lines.push(`Salary: ${job.salary}`);
  if (job.url) lines.push(job.url);
  if (job.reasoning) {
    lines.push("", "Why:", job.reasoning);
  }
  if (job.tailoring_hint) {
    lines.push("", "Tailoring hint:", job.tailoring_hint);
  }
  return lines.join("\n");
}

export function JobDrawer({
  job,
  onClose,
  onOpenDup,
  visibleJobs = [],
  onNavigate,
}: JobDrawerProps) {
  const qc = useQueryClient();

  const mark = useMutation({
    mutationFn: ({ id, action }: { id: number; action: JobAction }) =>
      markAction(id, action),
    onSuccess: (_, vars) => {
      qc.invalidateQueries({ queryKey: ["jobs"] });
      toast.success(`Marked ${vars.action}`, { duration: 2500 });
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Failed"),
  });

  const archive = useMutation({
    mutationFn: (id: number) => archiveJob(id),
    onSuccess: (_data, id) => {
      qc.invalidateQueries({ queryKey: ["jobs"] });
      toast.success("Archived", {
        duration: 5000,
        action: {
          label: "Undo",
          onClick: () => {
            unarchiveJob(id)
              .then(() => {
                toast.success("Unarchived");
                qc.invalidateQueries({ queryKey: ["jobs"] });
              })
              .catch((err: unknown) =>
                toast.error(err instanceof Error ? err.message : "Unarchive failed"),
              );
          },
        },
      });
      // Auto-advance is wired per-call via mutate(..., { onSuccess }) from
      // the button handler — see the Archive button below. Avoid a global
      // onClose() here so the per-call navigation handler gets its chance.
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Archive failed"),
  });

  // Blacklist the row's company: persists to `[filters].company_blacklist`
  // in settings.toml AND retroactively archives every existing row from
  // the same company. The next ingest cycle re-reads the file, so future
  // runs skip it — no restart needed.
  //
  // The toast carries a 10-second Undo that unarchives every row in the
  // currently visible set that belonged to the same company. The server
  // only reports the row count, so we capture the affected ids
  // client-side from ``visibleJobs`` before the call. The settings.toml
  // entry stays — we surface that limitation in the toast description.
  const blacklist = useMutation({
    mutationFn: (id: number) => blacklistCompany(id),
    onMutate: async (id) => {
      const target = visibleJobs.find((j) => j.id === id) ?? job;
      const norm = (target?.company_title ?? "").trim().toLowerCase();
      const affectedIds = norm
        ? visibleJobs
            .filter(
              (row) =>
                !row.is_archived &&
                (row.company_title ?? "").trim().toLowerCase() === norm,
            )
            .map((row) => row.id)
        : [];
      return { affectedIds };
    },
    onSuccess: (r, _id, ctx) => {
      qc.invalidateQueries({ queryKey: ["jobs"] });
      const undoIds = ctx?.affectedIds ?? [];
      const headline = r.added_to_blacklist
        ? `Blocked ${r.company} · archived ${r.archived_rows} row(s)`
        : `${r.company} already blocked · archived ${r.archived_rows} row(s)`;
      toast.success(headline, {
        // 10s Undo window per the redesign audit. The drawer's per-call
        // auto-advance still fires from the button site below.
        duration: 10_000,
        description:
          undoIds.length > 0
            ? `Undo restores ${undoIds.length} row(s). Remove the company from /settings to re-enable ingest.`
            : "Remove the company from /settings to re-enable ingest.",
        action:
          undoIds.length > 0
            ? {
                label: "Undo",
                onClick: () => {
                  Promise.all(undoIds.map((rowId) => unarchiveJob(rowId)))
                    .then(() => {
                      toast.success(`Restored ${undoIds.length} row(s)`);
                      qc.invalidateQueries({ queryKey: ["jobs"] });
                    })
                    .catch((err: unknown) =>
                      toast.error(
                        err instanceof Error ? err.message : "Undo failed",
                      ),
                    );
                },
              }
            : undefined,
      });
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Blacklist failed"),
  });

  // After any action (mark / archive / blacklist), auto-advance the
  // drawer to the NEXT row in the current sort. Captures the successor
  // BEFORE the mutation fires so optimistic list mutations (archive
  // optimistically removes the row; mark keeps it) don't confuse the
  // lookup. Returns a closure to invoke on mutation success.
  const captureAdvance = (): (() => void) => {
    if (!job || !onNavigate || visibleJobs.length === 0) {
      return () => onClose();
    }
    const idx = visibleJobs.findIndex((j) => j.id === job.id);
    if (idx < 0 || idx >= visibleJobs.length - 1) {
      // No row after this one (current is last / not in the visible set).
      // Fall through to onClose so the user isn't stranded.
      return () => onClose();
    }
    const next = visibleJobs[idx + 1];
    return () => onNavigate(next);
  };

  const handleMark = (action: JobAction) => {
    if (!job) return;
    const advance = captureAdvance();
    mark.mutate({ id: job.id, action }, { onSuccess: advance });
  };
  const handleArchive = () => {
    if (!job) return;
    const advance = captureAdvance();
    archive.mutate(job.id, { onSuccess: advance });
  };
  const handleBlacklist = () => {
    if (!job) return;
    const advance = captureAdvance();
    blacklist.mutate(job.id, { onSuccess: advance });
  };

  const copyJD = async (j: Job) => {
    try {
      await navigator.clipboard.writeText(buildJDText(j));
      toast.success("JD copied");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Copy failed");
    }
  };

  const copyHint = async (hint: string) => {
    try {
      await navigator.clipboard.writeText(hint);
      toast.success("Hint copied");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Copy failed");
    }
  };

  // ←/→ navigation between the visible rows. Skips when the drawer is
  // closed, when no navigator is wired, or when focus is inside an
  // input/textarea/contenteditable so typing doesn't move the drawer.
  useEffect(() => {
    if (!job || !onNavigate || visibleJobs.length === 0) return;
    const idx = visibleJobs.findIndex((j) => j.id === job.id);
    if (idx < 0) return;
    const handler = (e: KeyboardEvent) => {
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      const tgt = e.target as HTMLElement | null;
      if (tgt) {
        const tag = tgt.tagName;
        if (tag === "INPUT" || tag === "TEXTAREA" || tgt.isContentEditable) {
          return;
        }
      }
      if (e.key === "ArrowLeft" && idx > 0) {
        e.preventDefault();
        onNavigate(visibleJobs[idx - 1]);
      } else if (e.key === "ArrowRight" && idx < visibleJobs.length - 1) {
        e.preventDefault();
        onNavigate(visibleJobs[idx + 1]);
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [job, visibleJobs, onNavigate]);

  // TODO(backend): split `reasoning` into per-axis strings
  // (role_fit_reasoning, stack_match_reasoning, ...). Until then the
  // axis items share a hint that per-axis detail is unavailable and the
  // raw blob shows under the "Full reasoning" item below.
  const rawReasoning = job?.reasoning ?? null;
  const axisFallback = rawReasoning
    ? "Per-axis reasoning not yet provided by backend. See Full reasoning below."
    : "—";

  return (
    <ResizableDrawer
      open={job != null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      storageKey="job-drawer-width"
      defaultWidth={560}
    >
      {job && (
        <div className="grid gap-4">
          <header className="flex items-start justify-between gap-3">
            <div className="grid gap-1">
              <h3 className="text-xl font-semibold">{job.role_title}</h3>
              <p className="text-sm text-muted-foreground">
                {job.company_title}
                {job.role_location ? ` · ${job.role_location}` : ""}
                {job.work_type ? ` · ${job.work_type}` : ""}
              </p>
            </div>
            {/* Explicit close affordance alongside Esc + click-outside.
                ≥44px tap target on mobile so it lands reliably on touch
                devices where Esc doesn't exist; collapses to 8 units on
                desktop to match the v1 affordance. */}
            <button
              type="button"
              aria-label="Close"
              onClick={onClose}
              className="inline-flex size-11 shrink-0 items-center justify-center rounded-md border border-transparent text-muted-foreground hover:bg-accent hover:text-foreground sm:size-8"
            >
              <X className="size-4" />
            </button>
          </header>

          {/* Action rail: every user_action value reachable from one
              click. Current state gets variant=default + disabled; the
              others render as outlines so the drawer reads as
              "this is what you picked, these are the alternatives". */}
          <div className="flex flex-wrap items-center gap-2">
            <ActionButton
              icon={<CheckCircle2 className="size-4" />}
              label="Applied"
              action="applied"
              current={job.user_action}
              pending={mark.isPending}
              onClick={() => handleMark("applied")}
            />
            <ActionButton
              icon={<Star className="size-4" />}
              label="Queue"
              action="next"
              current={job.user_action}
              pending={mark.isPending}
              onClick={() => handleMark("next")}
            />
            <ActionButton
              icon={<Users className="size-4" />}
              label="Interview"
              action="interview"
              current={job.user_action}
              pending={mark.isPending}
              onClick={() => handleMark("interview")}
            />
            <ActionButton
              icon={<Trophy className="size-4" />}
              label="Offer"
              action="offer"
              current={job.user_action}
              pending={mark.isPending}
              onClick={() => handleMark("offer")}
            />
            <ActionButton
              icon={<Ban className="size-4" />}
              label="Rejected"
              action="rejected"
              current={job.user_action}
              pending={mark.isPending}
              onClick={() => handleMark("rejected")}
            />
            <ActionButton
              icon={<XCircle className="size-4" />}
              label="Skip"
              action="skipped"
              current={job.user_action}
              pending={mark.isPending}
              onClick={() => handleMark("skipped")}
            />
            <Button
              size="sm"
              variant="outline"
              disabled={archive.isPending}
              onClick={handleArchive}
            >
              <Archive className="size-4" />
              Archive
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={blacklist.isPending}
              onClick={handleBlacklist}
              title={`Block ${job.company_title} from future ingest + archive existing rows`}
            >
              <ShieldBan className="size-4" />
              Block company
            </Button>
            <Button size="sm" variant="outline" onClick={() => copyJD(job)}>
              <Copy className="size-4" />
              Copy JD
            </Button>
            {isLinkedInUrl(job.url) && job.url && (
              <a
                href={job.url}
                target="_blank"
                rel="noreferrer"
                className={cn(buttonVariants({ variant: "outline", size: "sm" }))}
              >
                <ExternalLink className="size-4" />
                Open in LinkedIn
              </a>
            )}
          </div>

          <div className="flex items-center gap-3">
            <ScoreBadge score={job.final_score} job={job} />
            <span className="text-sm text-muted-foreground">
              match {job.match_score ?? "—"} · risk {job.risk_score ?? "—"} · friction{" "}
              {job.friction_score ?? "—"}
            </span>
          </div>

          {/* 5-axis chip row. Always visible so the drawer surfaces the
              scoring shape even when per-axis reasoning isn't yet split. */}
          <ScoreBreakdown job={job} />

          {job.duplicate_of != null && (
            <section className="rounded-md border border-amber-400/40 bg-amber-50/60 px-3 py-2 text-sm text-amber-900 dark:border-amber-700/40 dark:bg-amber-950/30 dark:text-amber-200">
              <p>
                Also posted — semantically identical to{" "}
                <button
                  type="button"
                  onClick={() => onOpenDup?.(job.duplicate_of as number)}
                  className="font-medium underline underline-offset-2 hover:text-amber-700 dark:hover:text-amber-100"
                >
                  #{job.duplicate_of}
                </button>
                {typeof job.semantic_sim === "number" && (
                  <> (similarity {Math.round(job.semantic_sim * 100)}%)</>
                )}
                . Scores copied from that row.
              </p>
            </section>
          )}

          {/* Per-axis reasoning now lives in the HoverCard tooltips on
              the ScoreBreakdown chips above (hover any ROLE/STACK/AI/$/
              GROWTH pill) — this accordion only carries the operator-
              consumed copy: tailoring hint + full raw reasoning. Both
              open by default so nothing is one click away. */}
          <Accordion type="multiple" defaultValue={["tailoring", "raw"]}>
            <AccordionItem value="tailoring">
              <AccordionTrigger>
                <span className="text-sm font-medium">Tailoring hint</span>
              </AccordionTrigger>
              <AccordionContent>
                <div className="flex items-start justify-between gap-2">
                  <p className="whitespace-pre-wrap text-sm">
                    {job.tailoring_hint ?? "—"}
                  </p>
                  {job.tailoring_hint && (
                    <button
                      type="button"
                      aria-label="Copy tailoring hint"
                      title="Copy tailoring hint"
                      onClick={() => copyHint(job.tailoring_hint as string)}
                      className="inline-flex size-7 shrink-0 items-center justify-center rounded-md border border-transparent text-muted-foreground hover:bg-accent hover:text-foreground"
                    >
                      <Copy className="size-4" />
                    </button>
                  )}
                </div>
              </AccordionContent>
            </AccordionItem>
            <AccordionItem value="raw">
              <AccordionTrigger>
                <span className="text-sm font-medium">Full reasoning (raw)</span>
              </AccordionTrigger>
              <AccordionContent>
                <p className="whitespace-pre-wrap text-sm">
                  {rawReasoning ?? "—"}
                </p>
              </AccordionContent>
            </AccordionItem>
          </Accordion>

          {onNavigate && (
            <SimilarJobs job={job} pool={visibleJobs} onOpen={onNavigate} />
          )}

          {job.url && (
            <a
              className="inline-flex items-center gap-1 text-sm text-sky-600 hover:underline"
              href={job.url}
              target="_blank"
              rel="noreferrer"
            >
              <ExternalLink className="size-4" />
              Open JD
            </a>
          )}
        </div>
      )}
    </ResizableDrawer>
  );
}

/** Single action-rail button. Highlights as primary when it matches
 *  ``current`` so the drawer reads "this is the picked state, the
 *  others are alternatives". Disabled when already the current state
 *  (idempotent; re-clicking does not re-emit the mutation). */
function ActionButton({
  icon,
  label,
  action,
  current,
  pending,
  onClick,
}: {
  icon: React.ReactNode;
  label: string;
  action: JobAction;
  current: JobAction | null | undefined;
  pending: boolean;
  onClick: () => void;
}) {
  const isCurrent = current === action;
  return (
    <Button
      size="sm"
      variant={isCurrent ? "default" : "outline"}
      disabled={pending || isCurrent}
      onClick={onClick}
      aria-pressed={isCurrent}
    >
      {icon}
      {label}
    </Button>
  );
}
