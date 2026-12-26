import { useEffect, useId, useRef, useState } from "react";

import { MixedReplyReview } from "@/components/mixed-reply-review";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { t, type Locale } from "@/i18n";
import { TodayFollowup, TodayReplyButton } from "@/components/today-reminders";
import { getJobState, type JobAction, type JobPostingDTO, type ReviewedJobState } from "@/lib/jobs-api";
import { mixedReplySignals, reviewReply, type ReplyEvent, type ReplyReview } from "@/lib/reply-suggestion";
import copy from "@/messages/lanes/reply-suggestion.json";
import { SourceCredit } from "@/components/source-credit";

type Target = Pick<JobPostingDTO, "id" | "title" | "company" | "action"> &
  Partial<Pick<JobPostingDTO, "source" | "url">>;

const REVIEW_WINDOW_MS = 10 * 60_000;

type Props = {
  ownerId?: string;
  locale: Locale;
  job: Target;
  onConfirm: (action: JobAction, selected: JobPostingDTO | undefined, expected: ReviewedJobState) => void;
};
type Review = Exclude<ReplyReview, { kind: "suggest" }> |
  { kind: "error" | "changed" | "expired" } |
  (Extract<ReplyReview, { kind: "suggest" }> & { version: string | null; expiresAt: number; target: Target; selected?: JobPostingDTO });

export function ReplySuggestion({ locale, job, onConfirm, ownerId }: Props) {
  const text = copy[locale];
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [message, setMessage] = useState("");
  const [result, setResult] = useState<Review | null>(null);
  const [checking, setChecking] = useState(false);
  const request = useRef<AbortController | null>(null);

  useEffect(() => () => request.current?.abort(), []);

  function close() {
    request.current?.abort();
    request.current = null;
    setMessage("");
    setResult(null);
    setOpen(false);
    setChecking(false);
    trigger.current?.focus();
  }

  function reviewText() {
    if (request.current || !message.trim()) return;
    const suggestion = reviewReply(message, job.action);
    if (suggestion.kind !== "suggest") {
      setResult(suggestion);
      return;
    }
    void checkTarget(suggestion.action, suggestion.evidence);
  }

  async function checkTarget(action: ReplyEvent, evidence: string, selected?: JobPostingDTO,
    confirmation?: Extract<Review, { kind: "suggest" }>) {
    if (request.current) return;
    const target = selected ?? job;
    const controller = new AbortController();
    request.current = controller;
    setChecking(true);
    try {
      // Both reads carry only the exact posting ID. Neither sends the pasted reply.
      const state = await getJobState(target.id, { signal: controller.signal });
      if (controller.signal.aborted) return;
      if (confirmation && Date.now() >= confirmation.expiresAt) {
        setResult({ kind: "expired" });
      } else if (state.archived || state.action !== target.action ||
                 (confirmation && (confirmation.target.id !== target.id ||
                                    confirmation.version !== state.updated_at))) {
        setResult({ kind: "changed" });
      } else if (!confirmation) {
        setResult({ kind: "suggest", action, evidence, target, selected,
          version: state.updated_at, expiresAt: Date.now() + REVIEW_WINDOW_MS });
      } else {
        close();
        onConfirm(action, selected, {
          updated_at: confirmation.version,
          expires_at: new Date(confirmation.expiresAt).toISOString(),
        });
      }
    } catch {
      if (!controller.signal.aborted) setResult({ kind: "error" });
    } finally {
      if (request.current === controller) {
        request.current = null;
        setChecking(false);
      }
    }
  }

  const signals = result?.kind === "mixed" ? mixedReplySignals(message) : [];

  return (
    <div className="space-y-2" id="reply-review">
      <TodayFollowup ownerId={ownerId} job={job} locale={locale} />
      <Button ref={trigger} type="button" variant="outline" className="min-h-11"
        aria-expanded={open} aria-controls={open ? id : undefined}
        onClick={() => open ? close() : setOpen(true)}>
        {text.open}
      </Button>
      {open && (
        <div id={id} className="space-y-3 rounded-lg border border-border p-3 text-sm">
          <label className="block space-y-2">
            <span>{text.prompt}</span>
            <Textarea dir="auto" className="max-h-48" value={message} readOnly={checking}
              maxLength={12000} autoComplete="off" spellCheck={false} aria-describedby={id + "-privacy"}
              onChange={(event) => { setMessage(event.target.value); setResult(null); }} />
          </label>
          <p id={id + "-privacy"} className="text-xs text-muted-foreground">{text.privacy}</p>
          <div className="flex flex-wrap gap-2">
            <Button type="button" className="h-auto min-h-11 whitespace-normal"
              disabled={!message.trim() || checking || result?.kind === "changed" || result?.kind === "suggest"}
              onClick={reviewText}>
              {checking && result?.kind !== "suggest" ? text.checking : text.check}
            </Button>
            <Button type="button" className="h-auto min-h-11 whitespace-normal" variant="ghost" onClick={close}>
              {text.clear}
            </Button>
          </div>
          <div role="status" aria-live="polite" className="space-y-1 [overflow-wrap:anywhere]">
            {result?.kind === "suggest" ? (
              <>
                <strong>{text[result.action]}</strong>
                <p><q dir="auto">{result.evidence}</q></p>
                <p>{text.suggest} · {t(locale, `jobs.status.${result.target.action}`)} → {t(locale, `jobs.status.${result.action}`)}</p>
                <p>{text.verify}</p>
                <p className="font-medium"><bdi>{result.target.company}</bdi> · <bdi>{result.target.title}</bdi>
                  {result.target.source && <> · <SourceCredit source={result.target.source} url={result.target.url} /></>}</p>
              </>
            ) : result ? <p>{text[result.kind]}</p> : null}
          </div>
          {result?.kind === "suggest" && <TodayReplyButton ownerId={ownerId} jobId={result.target.id} locale={locale} />}
          {signals.length > 0 && (
            <MixedReplyReview locale={locale} company={job.company} signals={signals} busy={checking}
              onReview={(target, action, evidence) => void checkTarget(action, evidence, target)} />
          )}
          {result?.kind === "suggest" && (
            <Button type="button" className="h-auto min-h-11 whitespace-normal"
              disabled={checking} onClick={() => void checkTarget(result.action, result.evidence, result.selected, result)}>
              {checking ? text.checking : text.apply}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
