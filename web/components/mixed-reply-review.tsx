import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { t, type Locale } from "@/i18n";
import { listJobs, type JobPostingDTO } from "@/lib/jobs-api";
import { allowsReplyAction, type ReplyEvent, type ReplySignal } from "@/lib/reply-suggestion";
import copy from "@/messages/lanes/reply-suggestion.json";

type Props = {
  locale: Locale;
  company: string;
  signals: ReplySignal[];
  busy: boolean;
  onReview: (job: JobPostingDTO, action: ReplyEvent, evidence: string) => void;
};

export function MixedReplyReview({ locale, company, signals, busy, onReview }: Props) {
  const text = copy[locale];
  const [all, setAll] = useState(false);
  const [page, setPage] = useState(1);
  const [loadedPage, setLoadedPage] = useState(0);
  const [rows, setRows] = useState<JobPostingDTO[]>([]);
  const [more, setMore] = useState(false);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [postingId, setPostingId] = useState("");
  const [signalAction, setSignalAction] = useState("");
  const loading = page !== loadedPage && !failed;
  const target = rows.find(row => row.id === postingId);
  const signal = signals.find(item => item.action === signalAction);
  const action = signal && signal.action !== "under_review" ? signal.action : null;
  const applicable = target && action && allowsReplyAction(target.action, action);

  useEffect(() => {
    const controller = new AbortController();
    // Only the company already on the open posting and page controls reach the API.
    listJobs({ ...(all ? {} : { company }), archived: false, sort: "recent", page, page_size: 50 },
      { signal: controller.signal }).then(result => {
      if (controller.signal.aborted) return;
      const active = result.items.filter(row => !row.archived &&
        ["open", "saved", "applied", "interview"].includes(row.action));
      setRows(previous => [...new Map([...(page === 1 ? [] : previous), ...active]
        .map(row => [row.id, row] as const)).values()]);
      setMore(result.has_next);
      setLoadedPage(page);
    }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [all, company, page, attempt]);

  function expandScope() {
    setPostingId("");
    setRows([]);
    setPage(1);
    setLoadedPage(0);
    setMore(false);
    setFailed(false);
    setAll(true);
  }

  return (
    <div className="space-y-3">
      <fieldset disabled={busy} className="space-y-2">
        <legend className="font-medium">{text.whichSignal}</legend>
        {signals.map(item => (
          <label key={item.action} className="flex min-h-11 items-start gap-2">
            <input type="radio" name="reply-signal" className="mt-1" value={item.action}
              checked={signalAction === item.action} onChange={() => setSignalAction(item.action)} />
            <span><strong>{text[item.action]}</strong><br /><q dir="auto">{item.evidence}</q></span>
          </label>
        ))}
      </fieldset>
      <label className="block space-y-1">
        <span className="font-medium">{text.whichApplication}</span>
        <select value={postingId} disabled={busy} onChange={event => setPostingId(event.target.value)}
          className="block min-h-11 w-full rounded-md border border-border bg-background px-2">
          <option value="">{text.chooseApplication}</option>
          {rows.map(row => (
            <option key={row.id} value={row.id} dir="auto">
              {row.title} · {row.company} · {t(locale, `jobs.status.${row.action}`)} · {row.id}
            </option>
          ))}
        </select>
      </label>
      <div className="flex flex-wrap gap-2">
        {more && !loading && !failed && (
          <Button type="button" variant="outline" disabled={busy}
            onClick={() => setPage(page + 1)}>{text.moreApplications}</Button>
        )}
        {!all && <Button type="button" variant="ghost" disabled={busy}
          onClick={expandScope}>{text.allCompanies}</Button>}
        {failed && <Button type="button" variant="outline" disabled={busy}
          onClick={() => { setFailed(false); setAttempt(attempt + 1); }}>{text.retry}</Button>}
      </div>
      <div role="status">
        {loading ? text.checking : failed ? text.error : null}
        {signal?.action === "under_review" ? text.keepStage :
          target && action && !applicable ? text.same : null}
      </div>
      <Button type="button" disabled={busy || !applicable}
        onClick={() => { if (target && signal && action && applicable) onReview(target, action, signal.evidence); }}>
        {text.reviewChoice}
      </Button>
    </div>
  );
}
