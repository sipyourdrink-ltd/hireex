import { useEffect, useId, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { t, type Locale } from "@/i18n";
import { getJobState, type JobAction, type JobPostingDTO } from "@/lib/jobs-api";
import { reviewReply, type ReplyReview } from "@/lib/reply-suggestion";
import copy from "@/messages/lanes/reply-suggestion.json";

type Props = {
  locale: Locale;
  job: Pick<JobPostingDTO, "id" | "title" | "company" | "action">;
  onConfirm: (action: JobAction) => void;
};
type Review = Exclude<ReplyReview, { kind: "suggest" }> |
  { kind: "error" | "changed" } |
  (Extract<ReplyReview, { kind: "suggest" }> & { version: string | null });

export function ReplySuggestion({ locale, job, onConfirm }: Props) {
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

  async function review(confirm: boolean) {
    if (request.current || !message.trim()) return;
    const suggestion = reviewReply(message, job.action);
    if (suggestion.kind !== "suggest") {
      setResult(suggestion);
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setChecking(true);
    try {
      // The two reads only carry the posting ID. Keep the pasted text out of API calls.
      const state = await getJobState(job.id, { signal: controller.signal });
      if (controller.signal.aborted) return;
      if (state.archived || state.action !== job.action) {
        setResult({ kind: "changed" });
      } else if (!confirm) {
        setResult({ ...suggestion, version: state.updated_at });
      } else if (result?.kind !== "suggest" || result.version !== state.updated_at ||
                 result.action !== suggestion.action) {
        setResult({ kind: "changed" });
      } else {
        close();
        onConfirm(suggestion.action);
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

  return (
    <div className="space-y-2">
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
              onClick={() => void review(false)}>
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
                <p>{text.suggest} · {t(locale, `jobs.status.${job.action}`)} → {t(locale, `jobs.status.${result.action}`)}</p>
                <p>{text.verify}</p>
                <p className="font-medium"><bdi>{job.company}</bdi> · <bdi>{job.title}</bdi></p>
              </>
            ) : result ? <p>{text[result.kind]}</p> : null}
          </div>
          {result?.kind === "suggest" && (
            <Button type="button" className="h-auto min-h-11 whitespace-normal"
              disabled={checking} onClick={() => void review(true)}>
              {checking ? text.checking : text.apply}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
