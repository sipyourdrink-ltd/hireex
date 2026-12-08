import { createElement } from "react";

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const routerMock = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  usePathname: () => "/data",
  useRouter: () => routerMock,
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) =>
    createElement("a", { href, ...props }, children),
}));

import { AccountPage, PrivacyPage } from "@/components/privacy";

type RecordedCall = { url: string; method: string; body: Record<string, unknown> | null };

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

const POSTING_ID = "78787878-1212-1212-1212-121212121212";

const EXPORT_DOCUMENT = {
  format_version: 1,
  exported_at: "2026-12-08T10:00:00Z",
  account: { user_id: "11111111-1111-1111-1111-111111111111" },
  profile: { version: 1, document: { full_name: "Ada" } },
  meta: {
    sections: {
      profile: 1,
      settings: 1,
      scores: 4,
      job_states: 2,
      job_events: 5,
      notifications: 2,
      discovery_runs: 1,
      discovery_events: 3,
      feedback: 1,
      sessions: 1,
    },
    secrets_included: false,
  },
};

const DELETION_RESULT = {
  user_id: "11111111-1111-1111-1111-111111111111",
  deleted: { scores: 4, notifications: 2, job_states: 2, feedback: 1 },
  retained: { corpus: "shared postings stay" },
  files_removed: true,
  audit_id: "22222222-2222-2222-2222-222222222222",
  deleted_at: "2026-12-08T10:30:00Z",
};

type Options = {
  exportStatus?: number;
  deleteStatus?: number;
  feedbackStatus?: number;
  feedbackStored?: boolean;
  feedbackExisting?: number;
  accountStatus?: number;
};

function installFetch(options: Options = {}) {
  const calls: RecordedCall[] = [];
  let feedbackTotal = options.feedbackExisting ?? 0;

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body
      ? (JSON.parse(String(init.body)) as Record<string, unknown>)
      : null;
    calls.push({ url, method, body: body ?? null });

    if (url.endsWith("/api/account")) {
      if (options.accountStatus && options.accountStatus !== 200) {
        return jsonResponse({ detail: "down" }, options.accountStatus);
      }
      return jsonResponse({
        id: "11111111-1111-1111-1111-111111111111",
        role: "owner",
        auth_mode: "local",
        created_at: "2026-12-01T09:00:00Z",
      });
    }
    if (url.endsWith("/api/settings/profile")) {
      return jsonResponse({
        profile: { full_name: "Ada Lovelace", headline: "Platform engineer" },
        version: 1,
      });
    }
    if (url.includes("/api/health")) {
      return jsonResponse({ status: "ok" });
    }

    if (url.endsWith("/api/privacy/export") && method === "GET") {
      if (options.exportStatus && options.exportStatus !== 200) {
        return jsonResponse({ detail: "down" }, options.exportStatus);
      }
      return jsonResponse(EXPORT_DOCUMENT);
    }
    if (url.endsWith("/api/privacy/account") && method === "DELETE") {
      if (options.deleteStatus && options.deleteStatus !== 200) {
        return jsonResponse({ detail: "down" }, options.deleteStatus);
      }
      return jsonResponse(DELETION_RESULT);
    }
    if (url.endsWith("/api/privacy/feedback") && method === "GET") {
      return jsonResponse(
        Array.from({ length: feedbackTotal }, (_value, index) => ({
          posting_id: `00000000-0000-0000-0000-${String(index + 1).padStart(12, "0")}`,
          verdict: "not_fit",
          reason: null,
          created_at: "2026-12-08T09:00:00Z",
        })),
      );
    }
    if (url.endsWith("/api/privacy/feedback") && method === "POST") {
      if (options.feedbackStatus === 404) {
        return jsonResponse({ detail: "Job not found" }, 404);
      }
      const stored = options.feedbackStored ?? true;
      if (stored) {
        feedbackTotal += 1;
      }
      return jsonResponse({ stored, total: feedbackTotal, limit: 500 });
    }

    return jsonResponse({ detail: "not mocked" }, 404);
  });

  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, calls };
}

beforeEach(() => {
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.lang = "en";
  document.documentElement.setAttribute("dir", "ltr");
  window.history.replaceState(null, "", "/data");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("data and privacy", () => {
  it("test_export_fetches_the_real_document_and_summarizes_every_section", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch();
    render(createElement(PrivacyPage, { locale: "en" }));

    expect(
      screen.getByRole("heading", { level: 1, name: "Data & privacy" }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Download JSON export" }));

    const result = await screen.findByTestId("privacy-export-result");
    expect(within(result).getByText("No secrets included.")).toBeInTheDocument();
    expect(within(result).getByText("Notifications: 2")).toBeInTheDocument();
    expect(within(result).getByText("Job history: 5")).toBeInTheDocument();
    expect(
      calls.some(
        (call) => call.method === "GET" && call.url.endsWith("/api/privacy/export"),
      ),
    ).toBe(true);
  });

  it("test_export_failure_is_explicit_and_offers_retry", async () => {
    const user = userEvent.setup();
    installFetch({ exportStatus: 503 });
    render(createElement(PrivacyPage, { locale: "en" }));

    await user.click(screen.getByRole("button", { name: "Download JSON export" }));
    expect(await screen.findByTestId("privacy-export-error")).toHaveTextContent(
      "The export could not be prepared.",
    );
    expect(screen.getByRole("button", { name: "Download JSON export" })).toBeEnabled();
  });

  it("test_deletion_needs_the_exact_typed_confirmation_and_cancel_is_a_noop", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch();
    render(createElement(PrivacyPage, { locale: "en" }));

    await user.click(screen.getByRole("button", { name: "Delete my account" }));
    let dialog = await screen.findByRole("dialog");
    await user.type(
      within(dialog).getByLabelText("Type DELETE MY DATA to confirm"),
      "delete my data",
    );
    await user.click(within(dialog).getByRole("button", { name: "Delete permanently" }));
    expect(await screen.findByTestId("privacy-delete-mismatch")).toHaveTextContent(
      "Type DELETE MY DATA exactly to confirm deletion.",
    );
    expect(
      calls.some((call) => call.method === "DELETE"),
    ).toBe(false);

    await user.click(within(dialog).getByRole("button", { name: "Keep my account" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(calls.some((call) => call.method === "DELETE")).toBe(false);

    await user.click(screen.getByRole("button", { name: "Delete my account" }));
    dialog = await screen.findByRole("dialog");
    await user.type(
      within(dialog).getByLabelText("Type DELETE MY DATA to confirm"),
      "DELETE MY DATA",
    );
    await user.click(within(dialog).getByRole("button", { name: "Delete permanently" }));

    await waitFor(() =>
      expect(calls.some((call) => call.method === "DELETE")).toBe(true),
    );
    const deletion = calls.find((call) => call.method === "DELETE");
    expect(deletion?.url.endsWith("/api/privacy/account")).toBe(true);
    expect(deletion?.body).toEqual({ confirm: "DELETE MY DATA" });

    const outcome = await screen.findByTestId("privacy-deleted");
    expect(within(outcome).getByText(/Removed 9 records/)).toBeInTheDocument();
    expect(within(outcome).getByText(/Files removed: yes/)).toBeInTheDocument();
    expect(within(outcome).getByText(/corpus: shared postings stay/)).toBeInTheDocument();
  });

  it("test_fit_feedback_validates_the_posting_id_and_reports_the_stored_total", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch({ feedbackExisting: 2 });
    render(createElement(PrivacyPage, { locale: "en" }));

    expect(await screen.findByTestId("privacy-feedback-count")).toHaveTextContent(
      "2 feedback entries stored.",
    );

    await user.click(screen.getByRole("button", { name: "Send feedback" }));
    expect(await screen.findByTestId("privacy-feedback-error")).toHaveTextContent(
      "Enter a valid posting UUID.",
    );
    expect(
      calls.some((call) => call.method === "POST" && call.url.endsWith("/api/privacy/feedback")),
    ).toBe(false);

    await user.type(screen.getByLabelText("Posting ID"), POSTING_ID);
    await user.click(screen.getByRole("combobox", { name: "Verdict" }));
    await user.click(await screen.findByRole("option", { name: "Good fit" }));
    await user.type(screen.getByLabelText("Why (optional)"), "Strong match on stack");
    await user.click(screen.getByRole("button", { name: "Send feedback" }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) => call.method === "POST" && call.url.endsWith("/api/privacy/feedback"),
        ),
      ).toBe(true),
    );
    const post = calls.find(
      (call) => call.method === "POST" && call.url.endsWith("/api/privacy/feedback"),
    );
    expect(post?.body).toEqual({
      posting_id: POSTING_ID,
      verdict: "fit",
      reason: "Strong match on stack",
    });
    expect(await screen.findByTestId("privacy-feedback-outcome")).toHaveTextContent(
      "Saved. 3 of 500 feedback entries are stored.",
    );
    expect(screen.getByTestId("privacy-feedback-count")).toHaveTextContent(
      "3 feedback entries stored.",
    );
  });

  it("test_unknown_posting_feedback_is_reported_as_missing", async () => {
    const user = userEvent.setup();
    installFetch({ feedbackStatus: 404 });
    render(createElement(PrivacyPage, { locale: "en" }));

    await user.type(screen.getByLabelText("Posting ID"), POSTING_ID);
    await user.click(screen.getByRole("button", { name: "Send feedback" }));
    expect(await screen.findByTestId("privacy-feedback-error")).toHaveTextContent(
      "That posting does not exist.",
    );
  });

  it("test_disclosure_matches_configured_services_and_links_are_valid", async () => {
    installFetch();
    render(createElement(PrivacyPage, { locale: "en" }));

    expect(screen.getByTestId("privacy-disclosure")).toHaveTextContent(
      "Text leaves it only through an integrations you enable yourself",
    );
    expect(screen.getByRole("link", { name: "Read the privacy policy" })).toHaveAttribute(
      "href",
      "/legal/privacy",
    );
    for (const link of screen.getAllByRole("link", { name: "Settings" })) {
      expect(link).toHaveAttribute("href", "/settings");
    }
    for (const link of screen.getAllByRole("link", { name: "Account" })) {
      expect(link).toHaveAttribute("href", "/account");
    }
  });

  it("test_privacy_page_renders_hebrew_copy_for_rtl", async () => {
    installFetch();
    render(createElement(PrivacyPage, { locale: "he" }));

    expect(
      screen.getByRole("heading", { level: 1, name: "נתונים ופרטיות" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "הורד ייצוא JSON" })).toBeInTheDocument();
  });
});

describe("account page", () => {
  it("test_account_summarizes_profile_identity_and_honest_sign_out", async () => {
    installFetch();
    render(createElement(AccountPage, { locale: "en" }));

    expect(await screen.findByTestId("account-profile")).toHaveTextContent("Ada Lovelace");
    expect(screen.getByTestId("account-profile")).toHaveTextContent("Platform engineer");
    const identity = screen.getByTestId("account-identity");
    expect(identity).toHaveTextContent("Owner");
    expect(identity).toHaveTextContent("Local single user");
    expect(identity).toHaveTextContent("Self-hosted");
    expect(identity).toHaveTextContent("11111111-1111-1111-1111-111111111111");
    expect(identity).toHaveTextContent("en");

    const signOut = screen.getByRole("button", { name: "Sign out" });
    expect(signOut).toBeDisabled();
    expect(screen.getByTestId("account-signout-note")).toHaveTextContent(
      "Sign-out is not available",
    );

    for (const link of screen.getAllByRole("link", { name: "Open settings" })) {
      expect(link).toHaveAttribute("href", "/settings");
    }
    for (const link of screen.getAllByRole("link", { name: "Data & privacy" })) {
      expect(link).toHaveAttribute("href", "/data");
    }
  });

  it("test_account_failure_is_explicit_and_retries", async () => {
    installFetch({ accountStatus: 500 });
    render(createElement(AccountPage, { locale: "en" }));

    expect(await screen.findByTestId("account-error")).toHaveTextContent(
      "The account could not be read.",
    );
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("test_account_renders_russian_copy", async () => {
    installFetch();
    render(createElement(AccountPage, { locale: "ru" }));

    expect(
      screen.getByRole("heading", { level: 1, name: "Аккаунт" }),
    ).toBeInTheDocument();
    expect(await screen.findByText("Ada Lovelace")).toBeInTheDocument();
    expect(screen.getByText("Самостоятельная установка")).toBeInTheDocument();
  });
});
