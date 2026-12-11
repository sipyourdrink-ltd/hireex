"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { localePath, type Locale } from "@/i18n";
import { API_BASE } from "@/lib/api-base";
import { readEvidence } from "@/lib/job-evidence";
import { getJobDetail, listRunJobs } from "@/lib/jobs-api";
import { evaluationToDrawerDetails } from "@/components/job-drawer";
import { jobDecision } from "@/lib/job-decision";
import { alreadyDone, chooseToday, finishToday, readToday, updateToday, type TodayPlan, type TodayRun } from "@/lib/today-action";
import copy from "@/messages/lanes/today-action.json";
import questionCopy from "@/messages/lanes/job-decision.json";

type Snapshot = { owner?: string; refresh: number; plan: TodayPlan | null; done: boolean; returning: boolean; seconds: number | null };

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
          selected = results.run;
          candidates = await Promise.all(results.items.slice(0, 3).map(async (job) => {
            const [detail, evidence] = await Promise.all([
              getJobDetail(job.id, {}, { signal: controller.signal }).catch(() => null),
              readEvidence(job.id, controller.signal).catch(() => null),
            ]);
            const evaluation = detail?.evaluation ? evaluationToDrawerDetails(locale, detail.evaluation) : null;
            return { job, ...jobDecision(job, evaluation, new Set(), evidence, detail?.public_check) };
          }));
        }
      } catch { /* Keep the last verified scope when history or scoped results cannot be read. */ }
      if (controller.signal.aborted) return;
      const plan = chooseToday(memory, now, selected, candidates);
      setSnapshot({ owner, refresh, plan, done: !!plan && alreadyDone(memory, plan, now), returning, seconds: memory.firstActionSeconds });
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

export function TodayActionCard({ snapshot, locale, onOpen, onDone }: {
  snapshot: Snapshot & { plan: TodayPlan }; locale: Locale; onOpen: () => void; onDone: () => void;
}) {
  const { plan } = snapshot;
  const text = copy[locale];
  const question = questionCopy[locale];
  const reason = plan.kind === "question" && plan.reason in question ? question[plan.reason as keyof typeof question]
    : text[plan.reason as keyof typeof text] ?? text.unavailable;
  return <section data-testid="today-action" aria-label={text.title} className="today-card today-next min-w-0 space-y-3 rounded-xl border p-5">
    <h2 className="text-lg font-semibold">{snapshot.done ? text.done : text.title}</h2>
    {snapshot.done ? <p role="status">{text.doneBody}{snapshot.seconds !== null && <> · {text.timing.replace("{seconds}", String(snapshot.seconds))}</>}</p> : <>
      {snapshot.returning && <p>{text.returning}</p>}
      <p className="[overflow-wrap:anywhere]">{reason}{plan.subject && <> · <bdi>{plan.subject}</bdi></>}</p>
      <p>{text.five}</p>
      <div className="flex flex-wrap gap-2">
        <Button asChild className="min-h-11"><Link onClick={onOpen} href={localePath(locale, plan.href)}>{text[plan.kind]}</Link></Button>
        <Button type="button" variant="outline" className="min-h-11" onClick={onDone}>{text.mark}</Button>
      </div>
      <Link className="inline-flex min-h-11 items-center underline" href={localePath(locale, plan.runId
        ? `/discovery?run_id=${encodeURIComponent(plan.runId)}` : "/jobs")}>{text.longer}</Link>
    </>}
  </section>;
}
