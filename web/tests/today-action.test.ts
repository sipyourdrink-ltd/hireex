import { beforeEach, expect, it, vi } from "vitest";
import { alreadyDone, chooseToday, finishToday, readToday, rememberReply, remindOn, updateToday } from "@/lib/today-action";
import { posting } from "./fixtures/review-jobs";

const now = Date.parse("2026-12-10T12:00:00Z");
const run = { id: "current", state: "ok" };
const candidate = { job: posting, question: "pay" as const, subject: null };
beforeEach(() => localStorage.clear());

it("prioritizes a real reply, a blocking question, a due reminder and finally the selected run", () => {
  vi.spyOn(Date, "now").mockReturnValue(now);
  remindOn("owner", posting.id, "2026-12-09");
  rememberReply("owner", "actual-reply");
  expect(chooseToday(readToday("owner"), now, run, [candidate])?.kind).toBe("reply");
  updateToday("owner", m => ({ ...m, reply: null }));
  expect(chooseToday(readToday("owner"), now, run, [candidate])?.kind).toBe("question");
  expect(chooseToday(readToday("owner"), now, run, [])?.kind).toBe("followup");
  expect(chooseToday(readToday("other"), now, run, [{ ...candidate, question: "review" }])?.kind).toBe("review");
  expect(readToday("other").reminders).toEqual([]);
  vi.restoreAllMocks();
});
it.each(["empty","automation_disabled","stalled","partial","failed","unavailable"])("keeps the selected %s run in the primary action", (state) => {
  const plan = chooseToday(readToday("owner"), now, { ...run, state }, []);
  expect(plan).toMatchObject({ kind: "search", job: null, reason: state, href: "/discovery?run_id=current" });
});
it("preserves a saved reply and due follow-up when history is unavailable", () => {
  remindOn("owner", posting.id, "2026-12-09");
  rememberReply("owner", "actual-reply");
  const memory = readToday("owner");
  expect(chooseToday(memory, now, "unavailable", [])).toMatchObject({ kind: "reply", job: "actual-reply" });
  expect(chooseToday({ ...memory, reply: null }, now, "unavailable", [])).toMatchObject({ kind: "followup", job: posting.id });
  expect(chooseToday(readToday("other"), now, null, [])).toBeNull();
});
it("remembers completion without a run, reopens for a newer reply and expires on the next day", () => {
  const clock = vi.spyOn(Date, "now").mockReturnValue(now);
  rememberReply("owner", "actual");
  const first = chooseToday(readToday("owner"),now,null,[])!;
  finishToday("owner",first);
  const done = chooseToday(readToday("owner"),now,null,[])!;
  expect(alreadyDone(readToday("owner"),done,now)).toBe(true);
  expect(chooseToday(readToday("owner"),now+86400000,null,[])).toBeNull();
  clock.mockReturnValue(now+1);
  rememberReply("owner","later");
  const next = chooseToday(readToday("owner"),now+1,null,[])!;
  expect(next.job).toBe("later");
  expect(alreadyDone(readToday("owner"),next,now+1)).toBe(false);
  vi.restoreAllMocks();
});

it("reopens a completed search check when the same run produces a blocking job", () => {
  vi.spyOn(Date, "now").mockReturnValue(now);
  try {
    const queued = chooseToday(readToday("owner"), now, { ...run, state: "queued" }, [])!;
    finishToday("owner", queued);
    const memory = readToday("owner");
    expect(alreadyDone(memory, queued, now)).toBe(true);
    const actionable = chooseToday(memory, now + 1000, run, [candidate])!;
    expect(actionable.kind).toBe("question");
    expect(alreadyDone(memory, actionable, now + 1000)).toBe(false);
  } finally {
    vi.restoreAllMocks();
  }
});
