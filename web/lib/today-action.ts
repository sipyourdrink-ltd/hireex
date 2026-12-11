import type { DecisionQuestion } from "@/lib/job-decision";
import type { JobPostingDTO, RunJobPage } from "@/lib/jobs-api";

type Reminder = { job: string; at: number };
type Draft = Pick<TodayPlan, "key" | "kind" | "job" | "runId">;
export type TodayMemory = {
  minutes: 2 | 5 | 15 | null;
  draft: Draft | null;
  lastVisit: number | null;
  reply: Reminder | null;
  reminders: Reminder[];
  done: string | null;
  doneAt: number | null;
  doneRun: string | null;
  firstActionSeconds: number | null;
};
const empty = (): TodayMemory => ({ minutes: null, draft: null, lastVisit: null, reply: null, reminders: [], done: null, doneAt: null, doneRun: null, firstActionSeconds: null });
const storageKey = (owner: string) => "hireex.today.v1." + owner;
function validReminder(value: unknown): value is Reminder {
  if (!value || typeof value !== "object") return false;
  const record = value as Partial<Reminder>;
  return typeof record.job === "string" && record.job.length > 0 && record.job.length <= 100 &&
    typeof record.at === "number" && Number.isFinite(record.at);
}
function readDraft(value: unknown): Draft | null {
  if (!value || typeof value !== "object") return null;
  const { key, kind, job, runId } = value as Partial<Draft>;
  const validId = (id: unknown): id is string => typeof id === "string" && id.length > 0 && id.length <= 100;
  if (!kind || !["reply", "followup", "review", "question", "search"].includes(kind) ||
      typeof key !== "string" || !key.startsWith(kind + "/") || key.length > 320 ||
      (runId !== null && !validId(runId))) return null;
  if (kind === "search") return job === null ? { kind, key, job, runId } : null;
  return validId(job) ? { kind, key, job, runId } : null;
}

export function readToday(owner?: string): TodayMemory {
  if (!owner) return empty();
  try {
    const raw = JSON.parse(localStorage.getItem(storageKey(owner)) ?? "{}");
    return {
      minutes: [2, 5, 15].includes(raw.minutes) ? raw.minutes : null,
      draft: readDraft(raw.draft),
      lastVisit: Number.isFinite(raw.lastVisit) ? raw.lastVisit : null,
      reply: validReminder(raw.reply) ? raw.reply : null,
      reminders: Array.isArray(raw.reminders) ? raw.reminders.filter(validReminder).slice(0, 50) : [],
      done: typeof raw.done === "string" ? raw.done : null,
      doneAt: Number.isFinite(raw.doneAt) ? raw.doneAt : null,
      doneRun: typeof raw.doneRun === "string" ? raw.doneRun : null,
      firstActionSeconds: Number.isFinite(raw.firstActionSeconds) ? raw.firstActionSeconds : null,
    };
  } catch { return empty(); }
}
export function updateToday(owner: string | undefined, change: (memory: TodayMemory) => TodayMemory): boolean {
  if (!owner) return false;
  try {
    localStorage.setItem(storageKey(owner), JSON.stringify(change(readToday(owner))));
    return true;
  } catch { return false; }
}
export function remindOn(owner: string | undefined, job: string, date: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) return false;
  const at = new Date(date + "T00:00:00").getTime();
  if (!Number.isFinite(at)) return false;
  return updateToday(owner, (memory) => ({
    ...memory, reminders: [{ job, at }, ...memory.reminders.filter((item) => item.job !== job)].slice(0, 50),
  }));
}
export function rememberReply(owner: string | undefined, job: string): boolean {
  return updateToday(owner, (memory) => ({ ...memory, reply: { job, at: Date.now() } }));
}

type Candidate = { job: JobPostingDTO; question: DecisionQuestion; subject: string | null };
export type TodayPlan = {
  key: string; kind: "reply" | "question" | "followup" | "review" | "search";
  href: string; job: string | null; reason: string; subject: string | null; runId: string | null;
};
export type TodayRun = { id: string; state: string; total?: number } | null | "unavailable";
// Retain one explicit stopping point. Rebuild links locally instead of saving URLs or posting text.
export function pauseToday(owner: string | undefined, { key, kind, job, runId }: TodayPlan) {
  return updateToday(owner, memory => ({ ...memory, draft: { key, kind, job, runId } }));
}

// A search can finish while paused. Its current status belongs to the same draft.
export function matchesDraft(draft: Draft | null, plan: TodayPlan) {
  return draft?.key === plan.key || (draft?.kind === "search" && plan.kind === "search" &&
    draft.runId !== null && draft.runId === plan.runId);
}

export function chooseToday(
  memory: TodayMemory, now: number, history: TodayRun, candidates: Candidate[],
): TodayPlan | null {
  const latest = currentPlan(memory, now, history, candidates);
  const draft = memory.draft;
  if (!draft || latest?.kind === "reply" || (latest && matchesDraft(draft, latest))) return latest;
  const detail = draft.kind === "question" || draft.kind === "review" ? "&detail=match" : "";
  const href = draft.job ? `/jobs?job=${encodeURIComponent(draft.job)}${detail}`
    : draft.runId ? `/discovery?run_id=${encodeURIComponent(draft.runId)}` : "/discovery";
  return { ...draft, href, subject: null, reason: "draft" };
}

function currentPlan(
  memory: TodayMemory, now: number, history: TodayRun, candidates: Candidate[],
): TodayPlan | null {
  const run = history === "unavailable" ? null : history;
  const id = run?.id ?? null;
  function forJob(kind: TodayPlan["kind"], job: string, reason: string, key: string, subject: string | null = null): TodayPlan {
    const detail = kind === "question" || kind === "review" ? "&detail=match" : "";
    return { kind, key, job, reason, subject, runId: id, href: `/jobs?job=${encodeURIComponent(job)}${detail}` };
  }
  if (memory.reply) {
    const reply = memory.reply;
    return forJob("reply", reply.job, "realReply", `reply/${reply.job}/${reply.at}`);
  }
  const blocking = candidates.find((item) => item.question !== "review");
  if (blocking && run) return forJob("question", blocking.job.id, blocking.question,
    `question/${run.id}/${blocking.job.id}/${blocking.question}`, blocking.subject ?? blocking.job.title);
  const due = [...memory.reminders].filter((item) => item.at <= now).sort((a, b) => a.at - b.at)[0];
  if (due) return forJob("followup", due.job, "due", `followup/${due.job}/${due.at}`);
  if (run && candidates[0]) {
    return forJob("review", candidates[0].job.id, "observed", `review/${run.id}/${candidates[0].job.id}`, candidates[0].job.title);
  }
  if (history === "unavailable") {
    return { key: "search/history-unavailable", kind: "search", job: null, subject: null,
      reason: "historyUnavailable", runId: null, href: "/discovery" };
  }
  if (!run) {
    if (!memory.done || memory.doneRun !== null || !memory.doneAt ||
      new Date(memory.doneAt).toDateString() !== new Date(now).toDateString()) return null;
    return { key: memory.done, kind: "search", job: null, subject: null, reason: "empty", runId: null, href: "/jobs" };
  }
  return { key: `search/${run.id}/${run.state}`, kind: "search", job: null, subject: null,
    reason: run.state === "ok" && run.total === 0 ? "noOpen" : run.state,
    runId: id, href: `/discovery?run_id=${encodeURIComponent(run.id)}` };
}

export function alreadyDone(memory: TodayMemory, plan: TodayPlan, now: number) {
  if (matchesDraft(memory.draft, plan)) return false;
  if (!memory.doneAt || memory.doneRun !== plan.runId) return false;
  if (new Date(memory.doneAt).toDateString() !== new Date(now).toDateString()) return false;
  if (memory.done?.startsWith("search/") && memory.done !== plan.key) return false;
  return !memory.reply || memory.reply.at <= memory.doneAt;
}

export function finishToday(owner: string | undefined, plan: TodayPlan) {
  return updateToday(owner, (memory) => ({
    ...memory,
    draft: matchesDraft(memory.draft, plan) ? null : memory.draft,
    done: plan.key, doneAt: Date.now(), doneRun: plan.runId,
    reply: plan.kind === "reply" && memory.reply?.job === plan.job ? null : memory.reply,
    reminders: plan.kind === "followup" ? memory.reminders.filter((item) => item.job !== plan.job) : memory.reminders,
  }));
}

export type LatestJobs = Pick<RunJobPage, "run" | "items">;
