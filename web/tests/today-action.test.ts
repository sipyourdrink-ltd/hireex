import { createElement } from "react";
import { fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { TodayActionCard, useTodayAction } from "@/components/today-action";
import * as jobs from "@/lib/jobs-api";
import copy from "@/messages/lanes/today-action.json";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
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

afterEach(() => { vi.restoreAllMocks(); });

function card(plan: NonNullable<ReturnType<typeof chooseToday>>, locale: "en" | "ru" | "he" = "en",
  returning = false, owner = "owner") {
  const onOpen = vi.fn(), onDone = vi.fn();
  const view = render(createElement(TodayActionCard, {
    snapshot: { owner, refresh: 0, plan, done: false, returning, seconds: null },
    locale, onOpen, onDone,
  }));
  return { ...view, onOpen, onDone };
}

it.each(["en", "ru", "he"] as const)("lets a short session stop without opening or completing a task in %s", locale => {
  const text = copy[locale];
  const plan = chooseToday(readToday("owner"), now, run, [candidate])!;
  const view = card(plan, locale);
  const budget = screen.getByRole("combobox", { name: text.budget });
  fireEvent.change(budget, { target: { value: "5" } });
  expect(screen.getByRole("link", { name: text.question })).toBeVisible();
  expect(screen.queryByRole("link", { name: text.longer })).toBeNull();
  fireEvent.change(budget, { target: { value: "2" } });
  expect(screen.getByText(text.tooShort)).toBeVisible();
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.queryByRole("button", { name: text.mark })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: text.stop }));
  expect(screen.getByText(text.stopped)).toBeVisible();
  expect(view.onOpen).not.toHaveBeenCalled();
  expect(view.onDone).not.toHaveBeenCalled();
  expect(readToday("owner")).toMatchObject({ minutes: 2, done: null, draft: { key: plan.key } });
  expect(readToday("other")).toMatchObject({ minutes: null, draft: null });
  const stored = localStorage.getItem("hireex.today.v1.owner")!;
  expect(stored).not.toContain(posting.title);
  expect(stored).not.toContain(plan.href);
  fireEvent.click(screen.getByRole("button", { name: text.resume }));
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "15" } });
  expect(screen.getByRole("link", { name: text.longer })).toBeVisible();
});

it("restores one reversible draft after two weeks even when the latest run changes", () => {
  vi.spyOn(Date, "now").mockReturnValue(now);
  const original = chooseToday(readToday("owner"), now, run, [candidate])!;
  const first = card(original);
  fireEvent.click(screen.getByRole("button", { name: copy.en.stop }));
  first.unmount();
  const later = now + 14 * 86400000;
  const next = chooseToday(readToday("owner"), later, { id: "new", state: "ok" }, [])!;
  expect(next).toMatchObject({ key: original.key, href: original.href });
  const view = card(next, "en", true);
  expect(screen.getByText(copy.en.returning)).toBeVisible();
  expect(screen.getAllByRole("link")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: copy.en.stop }));
  expect(screen.queryByRole("link")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: copy.en.resume }));
  expect(screen.getByRole("link").getAttribute("href")).toContain(encodeURIComponent(posting.id));
  expect(view.onDone).not.toHaveBeenCalled();
  rememberReply("owner", "new-reply");
  const reply = chooseToday(readToday("owner"), later, run, [])!;
  expect(reply.kind).toBe("reply");
  finishToday("owner", reply);
  expect(readToday("owner").draft?.key).toBe(original.key);
  finishToday("owner", next);
  expect(readToday("owner").draft).toBeNull();
});

it("previews open jobs outside the empty run only on request, without changing the search", async () => {
  const preview = vi.spyOn(jobs, "listJobs").mockResolvedValue({
    items: [{ ...posting, action: "open" }], total: 7, page: 1, page_size: 5, has_next: true,
  });
  const plan = chooseToday(readToday("owner"), now, { ...run, state: "empty" }, [])!;
  const view = card(plan);
  expect(screen.getByText(copy.en.scope)).toBeVisible();
  expect(preview).not.toHaveBeenCalled();
  expect(screen.queryByRole("link", { name: copy.en.allOpen })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: copy.en.preview }));
  expect(await screen.findByText(copy.en.previewCount.replace("{count}", "7"))).toBeVisible();
  expect(preview.mock.calls[0][0]).toEqual({ action: "open", archived: false, closed: false, sort: "adjusted", page: 1, page_size: 5 });
  expect(screen.getByRole("link", { name: copy.en.allOpen }).getAttribute("href")).toContain("/jobs?view=review");
  expect(view.onOpen).not.toHaveBeenCalled();
  expect(localStorage.length).toBe(0);
});

it("does not offer a wider view when the preview fails", async () => {
  vi.spyOn(jobs, "listJobs").mockRejectedValue(new Error("offline"));
  card(chooseToday(readToday("owner"), now, { ...run, state: "empty" }, [])!);
  fireEvent.click(screen.getByRole("button", { name: copy.en.preview }));
  expect(await screen.findByText(copy.en.previewFailed)).toBeVisible();
  expect(screen.queryByRole("link", { name: copy.en.allOpen })).toBeNull();
});

it("does not claim a draft was saved if local storage is unavailable", () => {
  const plan = chooseToday(readToday("owner"), now, run, [candidate])!;
  const view = card(plan);
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("Storage disabled"); });
  fireEvent.click(screen.getByRole("button", { name: copy.en.stop }));
  expect(screen.getByRole("alert")).toHaveTextContent(copy.en.notSaved);
  expect(screen.getByRole("link", { name: copy.en.question })).toBeVisible();
  expect(view.onDone).not.toHaveBeenCalled();
});

it("ignores an invalid local budget and malformed draft", () => {
  localStorage.setItem("hireex.today.v1.owner", JSON.stringify({ minutes: -1, draft: { kind: "other", href: "wrong" } }));
  expect(readToday("owner")).toMatchObject({ minutes: null, draft: null });
  expect(chooseToday(readToday("owner"), now, null, [])).toBeNull();
});

it("offers a preview when a completed run has observations but no open roles", () => {
  const observed = { id: "current", state: "ok", total: 0 };
  card(chooseToday(readToday("owner"), now, observed, [])!);
  expect(screen.getByText(copy.en.scope)).toBeVisible();
  expect(screen.queryByText(copy.en.empty)).toBeNull();
  expect(screen.getByRole("button", { name: copy.en.preview })).toBeEnabled();
});

it("rechecks the same paused search and clears its draft even after the run state changed", () => {
  const first = card(chooseToday(readToday("owner"), now, { ...run, state: "queued" }, [])!);
  fireEvent.click(screen.getByRole("button", { name: copy.en.stop }));
  first.unmount();
  const plan = chooseToday(readToday("owner"), now + 14 * 86400000, { ...run, state: "empty" }, [])!;
  expect(plan.reason).toBe("empty");
  card(plan, "en", true);
  expect(screen.getByRole("button", { name: copy.en.preview })).toBeVisible();
  finishToday("owner", plan);
  expect(readToday("owner").draft).toBeNull();
});

it.each([null, 15] as const)("offers just one link at day 14 without a draft (budget %s)", async minutes => {
  vi.spyOn(Date, "now").mockReturnValue(now);
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({
    page: 1, page_size: 1, total: 1, items: [{ id: run.id }],
  })));
  vi.spyOn(jobs, "listRunJobs").mockResolvedValue({
    scope: "run", run: { ...run, state: "queued", status: "queued", observed_count: 0 },
    items: [], total: 0, page: 1, page_size: 5, has_next: false,
  });
  updateToday("owner", memory => ({ ...memory, minutes, lastVisit: now - 14 * 86400000 }));
  const { result } = renderHook(() => useTodayAction(true, "owner", "en", 0));
  await waitFor(() => expect(result.current.snapshot?.returning).toBe(true));
  const { snapshot, opened, done } = result.current;
  if (!snapshot?.plan) throw new Error("Expected the latest search");
  render(createElement(TodayActionCard, {
    snapshot: { ...snapshot, plan: snapshot.plan }, locale: "en", onOpen: opened, onDone: done,
  }));
  expect(screen.getAllByRole("link")).toHaveLength(1);
  expect(screen.getByRole("link", { name: copy.en.search })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: copy.en.stop }));
  expect(screen.getByRole("button", { name: copy.en.resume })).toBeVisible();
});
