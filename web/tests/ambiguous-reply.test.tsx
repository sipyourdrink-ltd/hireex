import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import JobsPage from "@/components/jobs-page";
import { JobDrawer } from "@/components/job-drawer";
import { ReplySuggestion } from "@/components/reply-suggestion";
import type { Locale } from "@/i18n";
import { getJobState, listJobs, type JobPostingDTO, type JobStateDTO } from "@/lib/jobs-api";
import { mixedReplySignals, reviewReply } from "@/lib/reply-suggestion";
import copy from "@/messages/lanes/reply-suggestion.json";

const navigation = vi.hoisted(() => ({ params: new URLSearchParams(), replace: vi.fn(), push: vi.fn() }));
vi.mock("next/navigation", () => ({
  usePathname: () => "/jobs", useSearchParams: () => navigation.params, useRouter: () => navigation,
}));
vi.mock("@/lib/jobs-api", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/jobs-api")>(), getJobState: vi.fn(), listJobs: vi.fn(),
}));

const titles = { a: "Data Engineer", b: "Platform Engineer" };
function posting(id: "a" | "b"): JobPostingDTO {
  return {
    id, title: titles[id], company: "Example Company", action: "applied", archived: false,
    url: "https://example.invalid/role", attribution: "Synthetic", source: "manual", source_job_id: id,
    location: null, work_type: null, salary_min: null, salary_max: null, salary_currency: null,
    salary_period: null, keywords: [], description: "Synthetic role", posted_at: null,
    collected_at: "2026-01-01", first_seen_at: "2026-01-01", last_seen_at: "2026-01-01",
    score: null, duplicate: null,
  };
}
const a = posting("a"), b = posting("b");
const state: JobStateDTO = { action: "applied", archived: false, updated_at: "2030-01-01T00:00:00Z", note: null, reason: null };
const read = vi.mocked(getJobState);
const list = vi.mocked(listJobs);
const locales: Locale[] = ["en", "ru", "he"];
const mixed = {
  en: "PRIVATE_EXAMPLE. We decided to move forward with other candidates for Platform Engineer. Your Data Engineer application is still under review.",
  ru: "PRIVATE_EXAMPLE. Мы решили продолжить с другими кандидатами на Platform Engineer. Отклик на Data Engineer ещё на рассмотрении.",
  he: "PRIVATE_EXAMPLE. החלטנו להתקדם עם מועמדים אחרים לתפקיד Platform Engineer. המועמדות לתפקיד Data Engineer עדיין בבדיקה.",
};
const terse = {
  en: "We decided to move forward with other candidates for Platform Engineer. Data Engineer is still under review.",
  ru: "Мы решили продолжить с другими кандидатами на Platform Engineer. Data Engineer ещё на рассмотрении.",
  he: "החלטנו להתקדם עם מועמדים אחרים לתפקיד Platform Engineer. Data Engineer עדיין בבדיקה.",
};
const forward = {
  en: "Thanks for the update.\n--- Forwarded message ---\n",
  ru: "Спасибо за письмо.\n--- Пересылаемое сообщение ---\n",
  he: "תודה על העדכון.\n--- הודעה שהועברה ---\n",
};
const tentative = { en: "We have not decided. ", ru: "Мы пока не решили. ", he: "טרם החלטנו. " };

beforeEach(() => {
  list.mockResolvedValue({ items: [a, b], page: 1, page_size: 50, total: 2, has_next: false });
  read.mockResolvedValue(state);
});
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); vi.resetAllMocks(); });

async function paste(locale: Locale, message = mixed[locale]) {
  const text = copy[locale];
  fireEvent.click(screen.getByRole("button", { name: text.open }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: message } });
  fireEvent.click(screen.getByRole("button", { name: text.check }));
  await screen.findAllByRole("option", { name: /Platform Engineer/ });
}
function selectUpdate(role: string, outcome: string) {
  const option = screen.getByRole("option", {
    name: name => name.includes(role) && name.includes(outcome),
  }) as HTMLOptionElement;
  fireEvent.change(screen.getByRole("combobox"), { target: { value: option.value } });
}
function choose(locale: Locale) {
  const text = copy[locale];
  selectUpdate(titles.b, text.rejected);
  fireEvent.click(screen.getByRole("button", { name: text.reviewChoice }));
}

it("abstains on an unmarked rejection but ignores a quoted rejection", async () => {
  const current = "We are still reviewing your application.";
  const old = "We decided to move forward with other candidates.";
  const confirm = vi.fn();
  render(<ReplySuggestion locale="en" job={a} onConfirm={confirm} />);
  await paste("en", current + " " + old);
  expect(screen.getByText(copy.en.mixed)).toBeVisible();
  expect(screen.getByRole("combobox")).toHaveValue("");
  fireEvent.change(screen.getByRole("textbox"), { target: { value: current + "\n> " + old } });
  fireEvent.click(screen.getByRole("button", { name: copy.en.check }));
  expect(screen.getByText(copy.en.unknown)).toBeVisible();
  expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
  expect(read).not.toHaveBeenCalled();
  expect(confirm).not.toHaveBeenCalled();
});

it("uses the explicitly selected role and outcome when two changes are possible", async () => {
  const confirm = vi.fn();
  render(<ReplySuggestion locale="en" job={a} onConfirm={confirm} />);
  await paste("en", "We invite you to an interview for Data Engineer. We decided to proceed with other candidates for Platform Engineer.");
  selectUpdate(titles.b, copy.en.rejected);
  expect(read).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: copy.en.reviewChoice }));
  const apply = await screen.findByRole("button", { name: copy.en.apply });
  expect(screen.getByText(/Platform Engineer/, { selector: "q" })).toBeVisible();
  expect(confirm).not.toHaveBeenCalled();
  await act(async () => { fireEvent.click(apply); });
  await vi.waitFor(() => expect(confirm).toHaveBeenCalledWith("rejected", b, expect.anything()));
});

it("distinguishes ongoing review from a past review of the rejected role", () => {
  const rejection = "We decided to move forward with other candidates for Platform Engineer.";
  const past = "Thank you for your patience while we were still considering your application for Platform Engineer.";
  expect(reviewReply(past + " " + rejection, "applied")).toMatchObject({
    kind: "suggest", action: "rejected",
  });
  for (const pending of [
    "We are still considering your Data Engineer application.",
    "We are still considering your application (Data Engineer).",
    "We are still considering your Data Engineer application after the first interview.",
    "We're still reviewing your application for Data Engineer.",
  ]) {
    expect(reviewReply(rejection + " " + pending, "applied")).toEqual({ kind: "mixed" });
  }
  for (const unrelated of [
    "We are still reviewing your feedback on our application process.",
    "We are still reviewing your request to delete your application data.",
  ]) {
    expect(reviewReply(rejection + " " + unrelated, "applied")).toMatchObject({
      kind: "suggest", action: "rejected",
    });
  }
  const hebrew = "החלטנו להתקדם עם מועמדים אחרים לתפקיד Platform Engineer. אנחנו עדיין שוקלים את מועמדותך לתפקיד Data Engineer.";
  expect(reviewReply(hebrew, "applied")).toEqual({ kind: "mixed" });
});

it("distinguishes a second pending role from a negated review", () => {
  const ru = "Мы решили продолжить с другими кандидатами на Platform Engineer. Мы продолжаем рассматривать отклик на Data Engineer.";
  expect(reviewReply(ru, "applied")).toEqual({ kind: "mixed" });
  const he = "איננו ממשיכים לבחון את מועמדותך. החלטנו להתקדם עם מועמדים אחרים.";
  expect(reviewReply(he, "applied")).toEqual({ kind: "unknown" });
  expect(mixedReplySignals(he)).toEqual([]);
});

describe.each(locales)("ambiguous reply in %s", locale => {
  const text = copy[locale];
  it("asks one role question and can leave a previously selected reply unlinked", async () => {
    const confirm = vi.fn();
    render(<ReplySuggestion locale={locale} job={a} onConfirm={confirm} />);
    await paste(locale);
    const field = screen.getByRole("combobox", { name: text.whichApplication });
    expect(field).toHaveValue("");
    expect(screen.queryAllByRole("radio")).toHaveLength(0);
    const unlinked = screen.getByRole("option", { name: text.leaveUnlinked }) as HTMLOptionElement;
    selectUpdate(titles.b, text.rejected);
    const review = screen.getByRole("button", { name: text.reviewChoice });
    expect(review).toBeEnabled();
    fireEvent.change(field, { target: { value: unlinked.value } });
    expect(field).toHaveDisplayValue(text.leaveUnlinked);
    expect(screen.getByText(text.unlinked)).toBeVisible();
    expect(review).toBeDisabled();
    fireEvent.click(review);
    expect(screen.queryByRole("button", { name: text.apply })).not.toBeInTheDocument();
    expect(read).not.toHaveBeenCalled();
    expect(confirm).not.toHaveBeenCalled();
  });

  it("keeps a terse status for the other role separate from the rejection", () => {
    expect(reviewReply(terse[locale], a.action)).toEqual({ kind: "mixed" });
    expect(mixedReplySignals(terse[locale])).toEqual([
      { action: "rejected", evidence: expect.stringContaining(titles.b) },
      { action: "under_review", evidence: expect.stringContaining(titles.a) },
    ]);
  });
  it("keeps applications still being considered separate from a rejection", async () => {
    const rejected = {
      en: "We decided to move forward with other candidates for Platform Engineer.",
      ru: "Мы решили продолжить с другими кандидатами на Platform Engineer.",
      he: "החלטנו להתקדם עם מועמדים אחרים לתפקיד Platform Engineer.",
    }[locale];
    const considering = {
      en: "We are still considering your application for Data Engineer.",
      ru: "Мы по-прежнему рассматриваем вашу кандидатуру на Data Engineer.",
      he: "אנחנו ממשיכים לבחון את מועמדותך לתפקיד Data Engineer.",
    }[locale];
    expect(reviewReply(considering, "applied")).toEqual({ kind: "unknown" });
    for (const message of [rejected + " " + considering, considering + " " + rejected]) {
      expect(reviewReply(message, "applied")).toEqual({ kind: "mixed" });
      expect(mixedReplySignals(message)).toEqual([
        { action: "rejected", evidence: expect.stringContaining(titles.b) },
        { action: "under_review", evidence: expect.stringContaining(titles.a) },
      ]);
    }
    expect(reviewReply(rejected + "\n> " + considering, "applied")).toMatchObject({
      kind: "suggest", action: "rejected",
    });
    const confirm = vi.fn();
    render(<ReplySuggestion locale={locale} job={a} onConfirm={confirm} />);
    await paste(locale, rejected + " " + considering);
    expect(screen.getByRole("combobox")).toHaveValue("");
    expect(screen.getByRole("button", { name: text.reviewChoice })).toBeDisabled();
    expect(screen.getByText(/Data Engineer/, { selector: "q" })).toBeVisible();
    expect(read).not.toHaveBeenCalled();
    expect(confirm).not.toHaveBeenCalled();
  });
  it("explains both latest-message signals and leaves the role and outcome unselected", async () => {
    const onConfirm = vi.fn();
    render(<ReplySuggestion locale={locale} job={a} onConfirm={onConfirm} />);
    await paste(locale);
    expect(screen.getByRole("combobox")).toHaveValue("");
    expect(screen.queryAllByRole("radio")).toHaveLength(0);
    expect(screen.getByRole("button", { name: text.reviewChoice })).toBeDisabled();
    expect(screen.getByText(/Platform Engineer/, { selector: "q" })).toBeVisible();
    expect(screen.getByText(/Data Engineer/, { selector: "q" })).toBeVisible();
    expect(read).not.toHaveBeenCalled();
    expect(JSON.stringify(list.mock.calls)).not.toContain("PRIVATE_EXAMPLE");
    expect(list.mock.calls[0][0]).toEqual({ company: a.company, archived: false, sort: "recent", page: 1, page_size: 50 });
    choose(locale);
    const confirm = await screen.findByRole("button", { name: text.apply });
    expect(onConfirm).not.toHaveBeenCalled();
    expect(read.mock.calls.map(([id]) => id)).toEqual(["b"]);
    await act(async () => { fireEvent.click(confirm); fireEvent.click(confirm); });
    expect(read.mock.calls.map(([id]) => id)).toEqual(["b", "b"]);
    expect(JSON.stringify(read.mock.calls)).not.toContain("PRIVATE_EXAMPLE");
    expect(onConfirm.mock.calls).toEqual([["rejected", b, { updated_at: state.updated_at, expires_at: expect.any(String) }]]);
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("allows a single outcome about another role to be assigned explicitly", async () => {
    const ambiguous = {
      en: "For the other role, we decided to move forward with other candidates.",
      ru: "По другой вакансии мы решили продолжить с другими кандидатами.",
      he: "בעניין משרה אחרת, החלטנו להתקדם עם מועמדים אחרים.",
    };
    const confirm = vi.fn();
    render(<ReplySuggestion locale={locale} job={a} onConfirm={confirm} />);
    fireEvent.click(screen.getByRole("button", { name: text.open }));
    fireEvent.change(screen.getByRole("textbox"), { target: { value: ambiguous[locale] } });
    fireEvent.click(screen.getByRole("button", { name: text.check }));
    await screen.findAllByRole("option", { name: /Platform Engineer/ });
    expect(screen.getByRole("combobox")).toHaveValue("");
    expect(screen.queryAllByRole("radio")).toHaveLength(0);
    choose(locale);
    const apply = await screen.findByRole("button", { name: text.apply });
    expect(confirm).not.toHaveBeenCalled();
    await act(async () => { fireEvent.click(apply); });
    await vi.waitFor(() => expect(confirm).toHaveBeenCalledWith("rejected", b, expect.anything()));
  });

  it("ignores forwarded signals and provisional wording", () => {
    for (const input of [forward[locale] + mixed[locale], tentative[locale] + mixed[locale]]) {
      expect(reviewReply(input, "applied").kind).toBe("unknown");
      expect(mixedReplySignals(input)).toEqual([]);
    }
  });

  it("dismisses without updating and clears pasted text on reopening", async () => {
    const confirm = vi.fn();
    render(<ReplySuggestion locale={locale} job={a} onConfirm={confirm} />);
    await paste(locale);
    selectUpdate(titles.a, text.under_review);
    expect(screen.getByText(text.keepStage)).toBeVisible();
    expect(screen.getByRole("button", { name: text.reviewChoice })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: text.clear }));
    fireEvent.click(screen.getByRole("button", { name: text.open }));
    expect(screen.getByRole("textbox")).toHaveValue("");
    expect(read).not.toHaveBeenCalled();
    expect(confirm).not.toHaveBeenCalled();
  });

  it("expires the review and refuses a newer record version before applying", async () => {
    const clock = vi.spyOn(Date, "now").mockReturnValue(1_000);
    const confirm = vi.fn();
    render(<ReplySuggestion locale={locale} job={a} onConfirm={confirm} />);
    await paste(locale);
    choose(locale);
    const apply = await screen.findByRole("button", { name: text.apply });
    clock.mockReturnValue(601_000);
    fireEvent.click(apply);
    expect(await screen.findByText(text.expired)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: text.check }));
    await screen.findAllByRole("option", { name: /Platform Engineer/ });
    choose(locale);
    const nextApply = await screen.findByRole("button", { name: text.apply });
    read.mockResolvedValueOnce({ ...state, updated_at: "rev-4" });
    fireEvent.click(nextApply);
    expect(await screen.findByText(text.changed)).toBeVisible();
    expect(confirm).not.toHaveBeenCalled();
  });
});

it("routes a confirmed choice through the drawer to the second application", async () => {
  const onRowAction = vi.fn(), onOpenJobChange = vi.fn();
  render(<JobDrawer locale="en" job={a} details={null} previousJobId={null} nextJobId={null}
    onRowAction={onRowAction} onOpenJobChange={onOpenJobChange} />);
  await paste("en");
  choose("en");
  const confirmChange = await screen.findByRole("button", { name: copy.en.apply });
  await act(async () => { fireEvent.click(confirmChange); });
  await vi.waitFor(() => expect(onRowAction.mock.calls).toEqual([["rejected", b, { updated_at: state.updated_at, expires_at: expect.any(String) }]]));
  expect(onOpenJobChange).toHaveBeenCalledWith(null);
});

it("never applies an archived target or a late confirmation after dismissal", async () => {
  const confirm = vi.fn();
  render(<ReplySuggestion locale="en" job={a} onConfirm={confirm} />);
  await paste("en");
  read.mockResolvedValueOnce({ ...state, archived: true });
  choose("en");
  expect(await screen.findByText(copy.en.changed)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: copy.en.clear }));
  await paste("en");
  choose("en");
  const apply = await screen.findByRole("button", { name: copy.en.apply });
  let finish!: (value: JobStateDTO) => void;
  read.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  fireEvent.click(apply);
  fireEvent.click(screen.getByRole("button", { name: copy.en.clear }));
  await act(async () => { finish(state); });
  expect(confirm).not.toHaveBeenCalled();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
});


it.each([200, 409])("posts only the selected ID, action and revision through JobsPage (%i)", async status => {
  navigation.params = new URLSearchParams("job=a");
  const payloads: unknown[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const response = (body: unknown, code = 200) => new Response(JSON.stringify(body), {
      status: code, headers: { "content-type": "application/json" },
    });
    if (url.endsWith("/jobs/actions")) {
      payloads.push(JSON.parse(String(init?.body)));
      return status === 409 ? response({ detail: "review_expired" }, 409) : response({
        previous: [{ action: "applied", archived: false }], current: [{ action: "rejected", archived: false }],
        undo_token: "synthetic-undo", affected: 1,
      });
    }
    if (url.match(/\/jobs\/a(?:\?|$)/)) return response({ item: a, previous_id: null, next_id: null, evaluation: null });
    if (url.endsWith("/account")) return response({ role: "owner" });
    if (url.endsWith("/demo/status")) return response({}, 404);
    if (url.endsWith("/settings/profile")) return response({ version: 1, profile: { headline: "Synthetic" } });
    return response({});
  });
  vi.stubGlobal("fetch", fetchMock);
  const page = render(<JobsPage locale="en" />);
  await screen.findByRole("button", { name: copy.en.open });
  await paste("en");
  choose("en");
  const confirmChange = await screen.findByRole("button", { name: copy.en.apply });
  await act(async () => { fireEvent.click(confirmChange); });
  await vi.waitFor(() => expect(payloads).toHaveLength(1));
  expect(payloads[0]).toEqual({ action: "rejected", selection: { kind: "ids", ids: ["b"],
    expected: { updated_at: state.updated_at, expires_at: expect.any(String) } } });
  expect(JSON.stringify(fetchMock.mock.calls)).not.toContain("PRIVATE_EXAMPLE");
  // The test router applies the drawer's navigation on the next render.
  navigation.params = new URLSearchParams();
  page.rerender(<JobsPage locale="en" />);
  if (status === 409) {
    expect(await screen.findByTestId("jobs-action-error")).toHaveTextContent(copy.en.expired);
  } else {
    expect(await screen.findByTestId("jobs-undo")).toBeVisible();
  }
});

it("links each board posting before any mixed reply choice and excludes bad old links", async () => {
  const remote = { ...a, source: "remoteok", url: "https://remoteok.com/remote-jobs/101" };
  const jobicy = { ...b, source: "jobicy", url: "https://jobicy.com/jobs/202" };
  const invalid = { ...remote, id: "old", title: "Old employer link", url: "https://example.org/apply" };
  list.mockResolvedValue({ items: [remote, jobicy, invalid], page: 1, page_size: 50, total: 3, has_next: false });
  render(<ReplySuggestion locale="en" job={a} onConfirm={vi.fn()} />);
  await paste("en");
  expect(screen.queryByText(/Old employer link/)).not.toBeInTheDocument();
  const source = screen.getByRole("link", { name: "Remote OK" });
  expect(source).toHaveAttribute("href", remote.url);
  expect(source).toHaveAttribute("rel", "noopener");
  const other = screen.getByRole("link", { name: "Jobicy" });
  expect(other).toHaveAttribute("href", jobicy.url);
  expect(other.getAttribute("rel")).not.toContain("nofollow");
  selectUpdate(titles.a, copy.en.rejected);
  selectUpdate(titles.b, copy.en.rejected);
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "unlinked" } });
  expect(source).toBeVisible();
  expect(other).toBeVisible();
});
