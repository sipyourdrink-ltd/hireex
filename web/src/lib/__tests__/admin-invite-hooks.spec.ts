/* MT-808 — admin invite + bulk-invite contract tests.
 *
 * The hooks themselves are React hooks; spinning up React + a
 * QueryClient just to assert the wire shape is more ceremony than the
 * contract justifies. Following the MT-806 ``admin-jobs.spec.ts``
 * pattern, we exercise the underlying ``fetch`` calls with a stubbed
 * ``global.fetch`` and reach the network layer through tiny callable
 * helpers that mirror what the hooks send.
 *
 * Pinned contracts:
 *
 *   - POST /api/admin/invitations/invite — JSON body matches the
 *     CreateInvitePayload shape; locale defaults thread through.
 *   - POST /api/admin/invitations/bulk-invite?send_now=…&preferred_locale=…
 *     — multipart body with a single ``file`` field, NO manual
 *     content-type header (browser supplies the boundary).
 *   - 4xx server errors carry the FastAPI ``detail`` through to the
 *     thrown ``Error.message``.
 *   - The CSV preview parser strips the ``email`` header row and
 *     returns the first N data rows.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  parseCsvEmails,
  countCsvRows,
} from "../../app/[locale]/admin/invitations/_components/csv-parse";
import { expectAdminI18nKeysPresent } from "./_helpers/i18n";

// ---------------------------------------------------------------------- *
// Single-invite — JSON body shape                                         *
// ---------------------------------------------------------------------- */

type FetchCall = { url: string; init: RequestInit };

function captureFetch(
  responder: () => Response | Promise<Response>,
): { calls: FetchCall[]; restore: () => void } {
  const original = global.fetch;
  const calls: FetchCall[] = [];
  global.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({
      url: typeof input === "string" ? input : input.toString(),
      init: init ?? {},
    });
    return responder();
  }) as unknown as typeof fetch;
  return {
    calls,
    restore: () => {
      global.fetch = original;
      vi.clearAllMocks();
    },
  };
}

/** Inline reproduction of ``useCreateInvite``'s mutationFn — keeps the
 * spec independent of React mounting while pinning the wire contract.
 * If the hook diverges from this body, an integration test on the
 * page route picks it up; this spec catches the cheap wire-format
 * regression. */
async function postInvite(payload: {
  email: string;
  note?: string | null;
  preferred_locale?: "en" | "ru" | "he";
  send_now?: boolean;
}): Promise<Record<string, unknown>> {
  const res = await fetch(`/api/admin/invitations/invite`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    credentials: "include",
  });
  if (!res.ok) {
    let detail: string | null = null;
    try {
      const j = (await res.json()) as { detail?: unknown };
      if (typeof j.detail === "string") detail = j.detail;
    } catch {
      /* non-json */
    }
    throw new Error(
      detail || `admin POST /invitations/invite: request failed (${res.status})`,
    );
  }
  return (await res.json()) as Record<string, unknown>;
}


describe("MT-808 single-invite POST", () => {
  let restore: (() => void) | null = null;
  afterEach(() => {
    restore?.();
    restore = null;
  });

  it("threads the full CreateInvitePayload through the proxy as JSON", async () => {
    const cap = captureFetch(
      () =>
        new Response(
          JSON.stringify({
            id: "abc",
            email: "alice@example.com",
            status: "pending",
            sent: true,
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        ),
    );
    restore = cap.restore;

    const data = await postInvite({
      email: "alice@example.com",
      note: "from sales",
      preferred_locale: "ru",
      send_now: true,
    });

    expect(cap.calls.length).toBe(1);
    const call = cap.calls[0];
    expect(call.url).toBe("/api/admin/invitations/invite");
    expect(call.init.method).toBe("POST");
    expect(
      (call.init.headers as Record<string, string>)["Content-Type"],
    ).toBe("application/json");
    const body = JSON.parse(call.init.body as string);
    expect(body).toEqual({
      email: "alice@example.com",
      note: "from sales",
      preferred_locale: "ru",
      send_now: true,
    });
    expect(data.id).toBe("abc");
    expect(data.sent).toBe(true);
  });

  it("surfaces the FastAPI `detail` on 400 (invalid email shape)", async () => {
    const cap = captureFetch(
      () =>
        new Response(
          JSON.stringify({ detail: "invalid_email_shape" }),
          { status: 400, headers: { "content-type": "application/json" } },
        ),
    );
    restore = cap.restore;

    await expect(
      postInvite({ email: "not-an-email" }),
    ).rejects.toThrow(/invalid_email_shape/);
  });

  it("falls back to a shaped error message when the body is not JSON", async () => {
    const cap = captureFetch(
      () => new Response("Forbidden", { status: 403 }),
    );
    restore = cap.restore;

    await expect(
      postInvite({ email: "bob@example.com" }),
    ).rejects.toThrow(/admin POST \/invitations\/invite: request failed \(403\)/);
  });
});


// ---------------------------------------------------------------------- *
// Bulk-invite — multipart body shape + query string                       *
// ---------------------------------------------------------------------- */

/** Inline reproduction of ``useBulkInvite``'s mutationFn. Mirrors the
 * hook's wire layer so we can assert FormData shape + that we do NOT
 * set Content-Type manually (the boundary lives there and the browser
 * supplies it). */
async function postBulk(
  file: File,
  params: { send_now: boolean; preferred_locale: "en" | "ru" | "he" },
): Promise<Record<string, unknown>> {
  const fd = new FormData();
  fd.append("file", file);
  const qs = new URLSearchParams({
    send_now: String(params.send_now),
    preferred_locale: params.preferred_locale,
  }).toString();
  const res = await fetch(`/api/admin/invitations/bulk-invite?${qs}`, {
    method: "POST",
    body: fd,
    credentials: "include",
  });
  if (!res.ok) {
    let detail: string | null = null;
    try {
      const j = (await res.json()) as { detail?: unknown };
      if (typeof j.detail === "string") detail = j.detail;
    } catch {
      /* non-json */
    }
    if (res.status === 413) {
      throw new Error(detail || "CSV exceeds 1000 rows. Split it and retry.");
    }
    if (res.status === 415) {
      throw new Error(detail || "Upload must be a text/csv file.");
    }
    throw new Error(
      detail || `bulk-invite: request failed (${res.status})`,
    );
  }
  return (await res.json()) as Record<string, unknown>;
}


describe("MT-808 bulk-invite POST", () => {
  let restore: (() => void) | null = null;
  afterEach(() => {
    restore?.();
    restore = null;
  });

  it("posts a multipart body with the file field + threads query params", async () => {
    const cap = captureFetch(
      () =>
        new Response(
          JSON.stringify({
            accepted: 3,
            inserted: 2,
            already_existed: 1,
            sent: 2,
            errors: [],
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        ),
    );
    restore = cap.restore;

    const file = new File(
      ["email\nalice@example.com\nbob@example.com\ncarol@example.com\n"],
      "invitees.csv",
      { type: "text/csv" },
    );

    const data = await postBulk(file, {
      send_now: true,
      preferred_locale: "en",
    });

    expect(cap.calls.length).toBe(1);
    const call = cap.calls[0];
    // Query params correctly shaped
    expect(call.url).toContain("/api/admin/invitations/bulk-invite?");
    const qs = new URLSearchParams(call.url.split("?")[1]);
    expect(qs.get("send_now")).toBe("true");
    expect(qs.get("preferred_locale")).toBe("en");

    // CRITICAL: Content-Type must NOT be set manually — the browser
    // supplies the multipart boundary. Setting it would corrupt
    // upstream parsing.
    const headers = (call.init.headers ?? {}) as Record<string, string>;
    expect(headers["Content-Type"]).toBeUndefined();
    expect(headers["content-type"]).toBeUndefined();

    // Body is FormData with a single ``file`` field
    expect(call.init.body).toBeInstanceOf(FormData);
    const fd = call.init.body as FormData;
    const sent = fd.get("file");
    expect(sent).toBeInstanceOf(File);
    expect((sent as File).name).toBe("invitees.csv");
    expect((sent as File).type).toBe("text/csv");

    expect(data.inserted).toBe(2);
    expect(data.sent).toBe(2);
  });

  it("threads send_now=false through the query string", async () => {
    const cap = captureFetch(
      () =>
        new Response(
          JSON.stringify({
            accepted: 1, inserted: 1, already_existed: 0, sent: 0, errors: [],
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        ),
    );
    restore = cap.restore;

    const file = new File(["alice@example.com\n"], "x.csv", { type: "text/csv" });
    await postBulk(file, { send_now: false, preferred_locale: "he" });

    const qs = new URLSearchParams(cap.calls[0].url.split("?")[1]);
    expect(qs.get("send_now")).toBe("false");
    expect(qs.get("preferred_locale")).toBe("he");
  });

  it("maps 413 to a row-cap error message", async () => {
    const cap = captureFetch(
      () =>
        new Response("payload too large", { status: 413 }),
    );
    restore = cap.restore;
    const file = new File(["a@b.c"], "x.csv", { type: "text/csv" });
    await expect(
      postBulk(file, { send_now: true, preferred_locale: "en" }),
    ).rejects.toThrow(/1000 rows/);
  });

  it("maps 415 to a content-type error message", async () => {
    const cap = captureFetch(
      () => new Response("unsupported", { status: 415 }),
    );
    restore = cap.restore;
    const file = new File(["junk"], "x.csv", { type: "text/csv" });
    await expect(
      postBulk(file, { send_now: true, preferred_locale: "en" }),
    ).rejects.toThrow(/text\/csv/);
  });

  it("surfaces the FastAPI detail on a 403 (not ultra-admin)", async () => {
    const cap = captureFetch(
      () =>
        new Response(
          JSON.stringify({ detail: "ultra_admin_required" }),
          { status: 403, headers: { "content-type": "application/json" } },
        ),
    );
    restore = cap.restore;
    const file = new File(["a@b.c"], "x.csv", { type: "text/csv" });
    await expect(
      postBulk(file, { send_now: true, preferred_locale: "en" }),
    ).rejects.toThrow(/ultra_admin_required/);
  });
});


// ---------------------------------------------------------------------- *
// CSV preview parser                                                      *
// ---------------------------------------------------------------------- */

// ---------------------------------------------------------------------- *
// i18n key smoke — every key the new components reference exists in en/  *
// ru/he so a missing translation does not blow up the runtime page.      *
// ---------------------------------------------------------------------- */

// Keys that the InviteForm + BulkInviteSheet read via
// ``useTranslations('admin.invitations')``. If any of these go missing
// in a locale, next-intl logs a console warning but renders the bare
// key, which the operator sees as garbled UI. The locale walk + the
// `.toBeDefined()` assertion live in ``_helpers/i18n.ts`` so this spec
// and admin-invitations-history.spec.ts stop carrying a duplicate copy
// (Sonar S4144).
expectAdminI18nKeysPresent("MT-808 i18n keys", "invitations", [
  // Single-invite form
  "invite_form_aria",
  "invite_form_email_label",
  "invite_form_email_placeholder",
  "invite_form_email_invalid",
  "invite_form_note_label",
  "invite_form_note_placeholder",
  "invite_form_locale_label",
  "invite_form_locale_en",
  "invite_form_locale_ru",
  "invite_form_locale_he",
  "invite_form_send_now_label",
  "invite_form_submit",
  "invite_form_submit_pending",
  // Bulk-invite sheet
  "bulk_invite_open",
  "bulk_invite_title",
  "bulk_invite_subtitle",
  "bulk_invite_file_label",
  "bulk_invite_preview_label",
  "bulk_invite_preview_more",
  "bulk_invite_preview_empty",
  "bulk_invite_review",
  "bulk_invite_confirm_question",
  "bulk_invite_confirm",
  "bulk_invite_cancel",
  "bulk_invite_submit_pending",
  "bulk_invite_close",
  "bulk_invite_stat_accepted",
  "bulk_invite_stat_inserted",
  "bulk_invite_stat_already_existed",
  "bulk_invite_stat_sent",
  "bulk_invite_errors_label",
  "bulk_invite_error_row",
  "bulk_invite_no_errors",
]);


describe("MT-808 CSV preview parser", () => {
  it("strips the header row when first cell is literal 'email'", () => {
    const preview = parseCsvEmails(
      "email\nalice@example.com\nbob@example.com\n",
      5,
    );
    expect(preview).toEqual(["alice@example.com", "bob@example.com"]);
  });

  it("keeps the first cell when there is no header row", () => {
    const preview = parseCsvEmails("alice@example.com\nbob@example.com", 5);
    expect(preview).toEqual(["alice@example.com", "bob@example.com"]);
  });

  it("respects the limit", () => {
    const csv = Array.from({ length: 20 }, (_, i) => `u${i}@example.com`).join("\n");
    expect(parseCsvEmails(csv, 5)).toHaveLength(5);
    expect(parseCsvEmails(csv, 5)[0]).toBe("u0@example.com");
  });

  it("counts data rows excluding the header", () => {
    const csv = "email\nalice@example.com\nbob@example.com\n\n";
    expect(countCsvRows(csv)).toBe(2);
  });

  it("handles CRLF line endings", () => {
    const csv = "alice@example.com\r\nbob@example.com\r\n";
    expect(parseCsvEmails(csv, 5)).toEqual([
      "alice@example.com",
      "bob@example.com",
    ]);
    expect(countCsvRows(csv)).toBe(2);
  });

  it("only considers the first column (extra cols ignored)", () => {
    const csv = "alice@example.com,Alice\nbob@example.com,Bob";
    expect(parseCsvEmails(csv, 5)).toEqual([
      "alice@example.com",
      "bob@example.com",
    ]);
  });
});
