"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { localePath, type Locale } from "@/i18n";
import { API_BASE } from "@/lib/api-base";
import type { JobPostingDTO } from "@/lib/jobs-api";
import { readEvidence } from "@/lib/job-evidence";
import { getJobDetail, listJobs, listRunJobs } from "@/lib/jobs-api";
import { evaluationToDrawerDetails } from "@/components/job-drawer";
import { jobDecision } from "@/lib/job-decision";
import { alreadyDone, chooseToday, finishToday, matchesDraft, pauseToday, readToday, updateToday, type TodayPlan, type TodayRun } from "@/lib/today-action";
import copy from "@/messages/lanes/today-action.json";
import questionCopy from "@/messages/lanes/job-decision.json";
import { SourceCredit } from "@/components/source-credit";

type Snapshot = { posting?: JobPostingDTO; owner?: string; refresh: number; plan: TodayPlan | null; done: boolean; returning: boolean; seconds: number | null };

async function latestRunId(signal: AbortSignal): Promise<string | null> {
  const response = await fetch(`${API_BASE}/discovery/runs?page=1&page_size=1`, { cache: "no-store", signal });
  if (!response.ok) throw new Error("Discovery history unavailable");
  const history = await response.json();
  if (history?.page !== 1 || !Number.isSafeInteger(history.page_size) || history.page_size < 1 ||
      !Number.isSafeInteger(history.total) || !Array.isArray(history.items) ||
      history.items.length !== Math.min(history.total, history.page_size)) {
    throw new Error("Invalid discovery history page");
  }
  if (history.total === 0) return null;
  const id = history.items[0]?.id;
  if (typeof id !== "string" || !id.trim()) throw new Error("Missing discovery run ID");
  return id;
}

export function useTodayAction(enabled: boolean, owner: string | undefined, locale: Locale, refresh: number) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const visit = useRef<{ owner?: string; previous: number | null; start: number; seconds: number | null } | null>(null);
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    if (!visit.current || visit.current.owner !== owner) {
      visit.current = { owner, previous: readToday(owner).lastVisit, start: performance.now(), seconds: null };
      updateToday(owner, (memory) => ({ ...memory, lastVisit: Date.now() }));
    }
    async function load() {
      const now = Date.now();
      const memory = readToday(owner);
      const previous = visit.current?.previous;
      const returning = previous != null && now - previous >= 14 * 86400000;
      let selected: TodayRun = "unavailable";
      let candidates: Parameters<typeof chooseToday>[3] = [];
      try {
        const id = await latestRunId(controller.signal);
        selected = id === null ? null : { id, state: "unavailable" };
        if (id !== null) {
          const results = await listRunJobs(id, 1, { signal: controller.signal });
          selected = { ...results.run, total: results.total };
          const active = results.items.filter((job) => !job.closed).slice(0, 3);
          const reviewed = await Promise.all(active.map(async (job) => {
            const [detail, evidence] = await Promise.all([
              getJobDetail(job.id, {}, { signal: controller.signal }).catch(() => null),
              readEvidence(job.id, controller.signal).catch(() => null),
            ]);
            if (detail?.item.closed) return null;
            const evaluation = detail?.evaluation ? evaluationToDrawerDetails(locale, detail.evaluation) : null;
            return { job, ...jobDecision(job, evaluation, new Set(), evidence, detail?.public_check) };
          }));
          candidates = reviewed.filter((item) => item !== null);
        }
      } catch { /* Keep the last verified scope when history or scoped results cannot be read. */ }
      if (controller.signal.aborted) return;
      const plan = chooseToday(memory, now, selected, candidates);
      const posting = candidates.find((item) => item.job.id === plan?.job)?.job;
      setSnapshot({ owner, refresh, plan, posting, done: !!plan && alreadyDone(memory, plan, now), returning, seconds: memory.firstActionSeconds });
    }
    void load();
    return () => controller.abort();
  }, [enabled, owner, locale, refresh]);
  function opened() {
    if (!visit.current || visit.current.seconds !== null) return;
    const seconds = Math.max(0, Math.round((performance.now() - visit.current.start) / 1000));
    visit.current.seconds = seconds;
    updateToday(owner, (memory) => ({ ...memory, firstActionSeconds: seconds }));
  }
  function done() {
    if (!snapshot?.plan) return;
    opened();
    finishToday(owner, snapshot.plan);
    setSnapshot({ ...snapshot, done: true, seconds: visit.current?.seconds ?? null });
  }
  return { snapshot: enabled && snapshot?.owner === owner && snapshot?.refresh === refresh ? snapshot : null, opened, done };
}

function SearchPreview({ locale }: { locale: Locale }) {
  const text = copy[locale];
  const [count, setCount] = useState<number | "loading" | "failed" | null>(null);
  async function preview() {
    setCount("loading");
    try {
      // Same active filters as listRunJobs, without the single-run scope.
      const page = await listJobs({ action: "open", archived: false, closed: false, sort: "adjusted", page: 1, page_size: 5 });
      setCount(page.total);
    } catch { setCount("failed"); }
  }
  return <div className="space-y-2">
    <p>{text.scope}</p>
    {typeof count !== "number" && <Button type="button" variant="outline" className="min-h-11"
      disabled={count === "loading"} onClick={preview}>{text.preview}</Button>}
    <p role="status">{count === "failed" ? text.previewFailed :
      typeof count === "number" ? text.previewCount.replace("{count}", String(count)) : null}</p>
    {typeof count === "number" && count > 0 &&
      <Link className="inline-flex min-h-11 items-center underline" href={localePath(locale, "/jobs?view=review")}>
        {text.allOpen}
      </Link>}
  </div>;
}

type CardProps = {
  snapshot: Snapshot & { plan: TodayPlan }; locale: Locale; onOpen: () => void; onDone: () => void;
};

export function TodayActionCard(props: CardProps) {
  const { owner, plan } = props.snapshot;
  return <ActionSession key={JSON.stringify([owner, plan.key])} {...props} />;
}

function ActionSession({ snapshot, locale, onOpen, onDone }: CardProps) {
  const { owner, plan } = snapshot;
  const [memory] = useState(() => readToday(owner));
  const [minutes, setMinutes] = useState(memory.minutes);
  const [paused, setPaused] = useState(false);
  const [failed, setFailed] = useState(false);
  const estimate = plan.kind === "reply" ? 3 : 5;
  const fits = minutes === null || minutes >= estimate;
  const resuming = matchesDraft(memory.draft, plan);
  const empty = plan.kind === "search" && (plan.reason === "empty" || plan.reason === "noOpen") && !!plan.runId;
  const longer = !snapshot.returning && !resuming && !empty && (minutes === null || minutes >= 15);
  const text = copy[locale];
  const question = questionCopy[locale];
  const reason = plan.kind === "question" && plan.reason in question ? question[plan.reason as keyof typeof question]
    : text[plan.reason as keyof typeof text] ?? text.unavailable;
  return <section data-testid="today-action" aria-label={text.title} className="today-card today-next min-w-0 space-y-3 rounded-xl border p-5">
    <h2 className="text-lg font-semibold">{snapshot.done ? text.done : text.title}</h2>
    {snapshot.done ? <p role="status">{text.doneBody}{snapshot.seconds !== null && <> · {text.timing.replace("{seconds}", String(snapshot.seconds))}</>}</p>
      : paused ? <>
        <p role="status">{text.stopped}</p>
        <Button type="button" className="min-h-11" onClick={() => setPaused(false)}>{text.resume}</Button>
      </> : <>
      {snapshot.returning && <p>{text.returning}</p>}
      <p className="[overflow-wrap:anywhere]">{reason}{plan.subject && <> · <bdi>{plan.subject}</bdi></>}
        {plan.subject && snapshot.posting && <> · <SourceCredit source={snapshot.posting.source} url={snapshot.posting.url} /></>}</p>
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex flex-wrap items-center gap-2">
          <span>{text.budget}</span>
          <select className="min-h-11 rounded-md border border-border bg-background px-2" value={minutes ?? ""}
            onChange={event => {
              const value = Number(event.target.value);
              const next = value === 2 || value === 5 || value === 15 ? value : null;
              setMinutes(next);
              setFailed(!updateToday(owner, current => ({ ...current, minutes: next })));
            }}>
            <option value="">{text.noLimit}</option>
            {[2, 5, 15].map(n => <option key={n} value={n}>{text.minutes.replace("{n}", String(n))}</option>)}
          </select>
        </label>
        <span className="text-sm text-muted-foreground">{estimate === 3 ? text.three : text.five}</span>
      </div>
      {fits ? <>
        <div className="flex flex-wrap gap-2">
          <Button asChild className="min-h-11"><Link onClick={onOpen} href={localePath(locale, plan.href)}>{text[plan.kind]}</Link></Button>
          <Button type="button" variant="outline" className="min-h-11" onClick={onDone}>{text.mark}</Button>
        </div>
        {longer && <Link className="inline-flex min-h-11 items-center underline" href={localePath(locale, plan.runId
          ? `/discovery?run_id=${encodeURIComponent(plan.runId)}` : "/jobs")}>{text.longer}</Link>}
        {empty && <SearchPreview locale={locale} />}
      </> : <p role="status">{text.tooShort}</p>}
      <div>
        <Button type="button" variant="outline" className="h-auto min-h-11 whitespace-normal"
          onClick={() => {
            if (pauseToday(owner, plan)) setPaused(true);
            else setFailed(true);
          }}>{text.stop}</Button>
        {failed && <p role="alert">{text.notSaved}</p>}
      </div>
    </>}
  </section>;
}
