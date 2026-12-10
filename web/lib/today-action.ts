import type { DecisionQuestion } from "@/lib/job-decision";
import type { JobPostingDTO, RunJobPage } from "@/lib/jobs-api";

type Reminder = { job: string; at: number };
export type TodayMemory = {
  lastVisit: number | null;
  reply: Reminder | null;
  reminders: Reminder[];
  done: string | null;
  doneAt: number | null;
  doneRun: string | null;
  firstActionSeconds: number | null;
};
const empty = (): TodayMemory => ({ lastVisit: null, reply: null, reminders: [], done: null, doneAt: null, doneRun: null, firstActionSeconds: null });
const storageKey = (owner: string) => "hireex.today.v1." + owner;
function validReminder(value: unknown): value is Reminder {
  if (!value || typeof value !== "object") return false;
  const record = value as Partial<Reminder>;
  return typeof record.job === "string" && record.job.length > 0 && record.job.length <= 100 &&
    typeof record.at === "number" && Number.isFinite(record.at);
}
export function readToday(owner?: string): TodayMemory {
  if (!owner) return empty();
  try {
    const raw = JSON.parse(localStorage.getItem(storageKey(owner)) ?? "{}");
    return {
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
export type TodayRun = { id: string; state: string } | null | "unavailable";
export function chooseToday(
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
    reason: run.state, runId: id, href: `/discovery?run_id=${encodeURIComponent(run.id)}` };
}

export function alreadyDone(memory: TodayMemory, plan: TodayPlan, now: number) {
  if (!memory.doneAt || memory.doneRun !== plan.runId) return false;
  if (new Date(memory.doneAt).toDateString() !== new Date(now).toDateString()) return false;
  if (memory.done?.startsWith("search/") && memory.done !== plan.key) return false;
  return !memory.reply || memory.reply.at <= memory.doneAt;
}

export function finishToday(owner: string | undefined, plan: TodayPlan) {
  return updateToday(owner, (memory) => ({
    ...memory, done: plan.key, doneAt: Date.now(), doneRun: plan.runId,
    reply: plan.kind === "reply" && memory.reply?.job === plan.job ? null : memory.reply,
    reminders: plan.kind === "followup" ? memory.reminders.filter((item) => item.job !== plan.job) : memory.reminders,
  }));
}

export type LatestJobs = Pick<RunJobPage, "run" | "items">;
