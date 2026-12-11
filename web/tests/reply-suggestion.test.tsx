import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ReplySuggestion } from "@/components/reply-suggestion";
import { reviewReply } from "@/lib/reply-suggestion";
import { getJobState, type JobStateDTO } from "@/lib/jobs-api";

vi.mock("@/lib/jobs-api", () => ({ getJobState: vi.fn() }));
const read = vi.mocked(getJobState);
const job = { id: "a", company: "Example", title: "Engineer", action: "applied" } as const;
const state: JobStateDTO = { action: "applied", updated_at: "version-1", archived: false, note: null, reason: null };
const reply = "PRIVATE. We decided to move forward with other candidates.";

afterEach(() => vi.resetAllMocks());

describe("selected reply, without inbox metadata", () => {
  // Numbers are not posting IDs. Without mail headers we cannot verify roles or deduplicate a thread.
  it.each([
    ["We’ve decided to move forward with other candidates.","applied","rejected"],
    ["Спасибо за уделённое время. На этом этапе мы решили продолжить с другими кандидатами.","applied","rejected"],
    ["בקשה R42 התקבלה. נעדכן אותך בהמשך.","applied","reference"],
    ["Your profile looks like a match for these five new jobs. Apply today.","applied","unknown"],
    ["We’re closing one of the searches but would like to speak with you about the other one.","applied","mixed"],
    ["Давайте созвонимся на интервью в пятницу.\n> Ранее мы отказали вам по другой позиции.","applied","interview"],
    ["Regarding application Z81, we regret that we cannot proceed.","applied","reference"],
    ["לצערנו החלטנו להתקדם עם מועמדים אחרים.","applied","rejected"],
    ["На этот раз продолжить не сможем.","offer","same"],
    ["C-77 — Thank you for your interest. We will not proceed.","applied","reference"],
    ["Мы ещё не приняли окончательного решения. Вернёмся с ответом на следующей неделе.","applied","unknown"],
    ["We received application K44 for Platform Engineer. Thanks for applying.","applied","reference"],
    ["We would like to invite you to an interview.", "applied", "interview"],
    ["We are pleased to offer you the position of Engineer.", "interview", "offer"],
    ["קיבלנו את מועמדותך", "saved", "applied"],
    ["Мы получили ваш отклик.", "applied", "same"],
    ["Мы не получили ваш отклик", "saved", "unknown"],
    ["לא קיבלנו את מועמדותך", "saved", "unknown"],
    ["We're unable to invite you to an interview", "applied", "unknown"],
    ["We have not chosen to move forward with other candidates", "applied", "unknown"],
    ["Thank you for applying. Unfortunately we will not proceed.", "saved", "mixed"],
    ["We will not proceed.", "applied", "rejected"],
    ["We cannot proceed until we receive your documents.", "applied", "unknown"],
    ["We will not proceed without references.", "applied", "unknown"],
    ["We cannot proceed. Please submit your CV.", "applied", "unknown"],
    ["We have not decided to move forward with other candidates.", "applied", "unknown"],
    ["We are not ready to schedule an interview.", "applied", "unknown"],
    ["We've received your application. We decided to move forward with other candidates.", "applied", "mixed"],
    ["> We decided to move forward with other candidates.", "applied", "unknown"],
  ] as const)("reviews %s at %s as %s", (message, current, expected) => {
    const result = reviewReply(message, current);
    expect(result.kind === "suggest" ? result.action : result.kind).toBe(expected);
  });

  it.each([
    ["Спасибо, ответим завтра.\n---------- Пересылаемое сообщение ---------\nРешили продолжить с другими кандидатами.", "unknown"],
    ["We'll get back to you.\nFrom: Recruiting\nSent: Monday\nSubject: Earlier round\nWe decided to move forward with other candidates.", "unknown"],
    ["Our automated template is “We are pleased to offer you the position.”", "unknown"],
    ['For example: "We decided to move forward with other candidates."', "unknown"],
    ["You have not been selected yet. The review continues.", "unknown"],
    ["You have not been selected for an interview so far.", "unknown"],
    ["Before we schedule an interview, could you confirm your availability?", "unknown"],
    ["We decided to move forward with other candidates for Backend Engineer. Your Security Engineer application is still under review.", "mixed"],
  ] as const)("withholds ambiguous outcomes in %s", (message, kind) => {
    expect(reviewReply(message, "applied")).toEqual({ kind });
  });

  it.each([
    ["Приглашаем вас на собеседование в четверг.\n--- Пересылаемое сообщение ---\nРешили продолжить с другими кандидатами.", "interview", "Приглашаем вас на собеседование"],
    ["Мы решили продолжить с другими кандидатами.\n--- Пересылаемое сообщение ---\nПриглашаем вас на интервью.", "rejected", "решили продолжить с другими кандидатами"],
    ["We would like to invite you to an interview.\r\nFrom: Recruiting\r\nSent: Monday\r\nWe decided to move forward with other candidates.", "interview", "invite you to an interview"],
    ["We decided to move forward with other candidates.\nFrom: Recruiting\n\nSubject: Earlier round\nWe invite you to an interview.", "rejected", "decided to move forward with other candidates"],
    ["From: Recruiting\nLet us schedule an interview for Friday.", "interview", "schedule an interview"],
    ["You have not been selected for this role.", "rejected", "not been selected"],
    ["We are pleased to offer you the position.", "offer", "pleased to offer you the position"],
    ["Before Friday, let us schedule an interview.", "interview", "schedule an interview"],
    ["At Example we're pleased to offer you the position.", "offer", "pleased to offer you the position"],
  ] as const)("uses evidence only from the latest reply in %s", (message, action, evidence) => {
    expect(reviewReply(message, "applied")).toEqual({ kind: "suggest", action, evidence });
  });
});

function start() {
  const onConfirm = vi.fn();
  const view = render(<ReplySuggestion job={job} locale="en" onConfirm={onConfirm} />);
  fireEvent.click(screen.getByRole("button", { name: "Review a reply" }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: reply } });
  fireEvent.click(screen.getByRole("button", { name: "Check text" }));
  return { onConfirm, ...view };
}

it("confirms the selected status once, never sends the text and clears the draft", async () => {
  read.mockResolvedValue(state);
  const { onConfirm } = start();
  const confirm = await screen.findByRole("button", { name: "Confirm status" });
  expect(onConfirm).not.toHaveBeenCalled();
  const check = screen.getByRole("button", { name: "Check text" });
  expect(check).not.toBe(confirm);
  fireEvent.click(check);
  expect(read).toHaveBeenCalledTimes(1);
  expect(onConfirm).not.toHaveBeenCalled();
  expect(screen.getByText("Example")).toBeTruthy();
  await act(async () => { fireEvent.click(confirm); fireEvent.click(confirm); });
  expect(onConfirm.mock.calls).toEqual([["rejected", undefined, { updated_at: state.updated_at, expires_at: expect.any(String) }]]);
  expect(read.mock.calls).toEqual([
    ["a", { signal: expect.any(AbortSignal) }], ["a", { signal: expect.any(AbortSignal) }],
  ]);
  fireEvent.click(screen.getByRole("button", { name: "Review a reply" }));
  expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("");
});

it.each([{ updated_at: "newer" }, { archived: true }, { action: "offer" as const }])(
  "declines a stale confirmation %j", async (patch) => {
    read.mockResolvedValueOnce(state).mockResolvedValueOnce({ ...state, ...patch });
    const { onConfirm } = start();
    fireEvent.click(await screen.findByText("Confirm status"));
    expect(await screen.findByText(/application has changed/)).toBeTruthy();
    expect(onConfirm).not.toHaveBeenCalled();
  },
);

it("invalidates a suggestion on edit and handles a read failure", async () => {
  read.mockRejectedValueOnce(new Error("offline")).mockResolvedValue(state);
  const { onConfirm } = start();
  expect(await screen.findByText(/check the current status/)).toBeTruthy();
  fireEvent.click(screen.getByText("Check text"));
  await screen.findByText("Confirm status");
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "Thanks." } });
  expect(screen.queryByText("Confirm status")).toBeNull();
  fireEvent.click(screen.getByText("Check text"));
  expect(screen.getByText(/No clear update/)).toBeTruthy();
  expect(read).toHaveBeenCalledTimes(2);
  expect(onConfirm).not.toHaveBeenCalled();
});

it("discards a late confirmation when the drawer unmounts", async () => {
  let finish!: (value: JobStateDTO) => void;
  read.mockResolvedValueOnce(state).mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const { onConfirm, unmount } = start();
  fireEvent.click(await screen.findByText("Confirm status"));
  unmount();
  await act(async () => { finish(state); });
  expect(onConfirm).not.toHaveBeenCalled();
});
