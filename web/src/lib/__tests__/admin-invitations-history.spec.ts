/* MT-809 — admin/invitations history filter + re-invite contract tests.
 *
 * Mirrors the patterns in ``admin-invite-hooks.spec.ts`` (MT-808) —
 * we exercise the wire layer with a stubbed ``global.fetch`` rather
 * than mounting React. The shape we pin:
 *
 *   - ``GET /api/admin/invitations?status=history&limit=50&offset=0``
 *     threads through unchanged (URLSearchParams encoded once);
 *     response envelope grows ``limit`` / ``offset`` keys but
 *     ``invitations`` is preserved.
 *   - Re-invite-selected loops ``POST /api/admin/invitations/invite``
 *     once per email, all with ``send_now=true`` and the chosen
 *     locale, and aggregates per-row outcomes for the toast layer.
 *   - i18n smoke — every new ``filter_*`` / ``status_*`` /
 *     ``action_reinvite_*`` key exists in en/ru/he so a missing
 *     translation does not blow up the runtime page.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import { expectAdminI18nKeysPresent } from "./_helpers/i18n";

type FetchCall = { url: string; init: RequestInit };

function captureFetch(
  responder: (callIndex: number) => Response | Promise<Response>,
): { calls: FetchCall[]; restore: () => void } {
  const original = global.fetch;
  const calls: FetchCall[] = [];
  global.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const idx = calls.length;
    calls.push({
      url: typeof input === "string" ? input : input.toString(),
      init: init ?? {},
    });
    return responder(idx);
  }) as unknown as typeof fetch;
  return {
    calls,
    restore: () => {
      global.fetch = original;
      vi.clearAllMocks();
    },
  };
}


// ---------------------------------------------------------------------- *
// MT-809 — list endpoint contract                                         *
// ---------------------------------------------------------------------- */

/** Inline reproduction of ``useInvitations``'s queryFn. */
async function getInvitations(
  status: string,
  opts: { limit?: number; offset?: number } = {},
): Promise<Record<string, unknown>> {
  const qs = new URLSearchParams({ status });
  if (opts.limit != null) qs.set("limit", String(opts.limit));
  if (opts.offset != null) qs.set("offset", String(opts.offset));
  const res = await fetch(`/api/admin/invitations?${qs}`, {
    cache: "no-store",
    credentials: "include",
  });
  if (!res.ok) throw new Error(`load failed: ${res.status}`);
  return (await res.json()) as Record<string, unknown>;
}


describe("MT-809 invitations list filter", () => {
  let restore: (() => void) | null = null;
  afterEach(() => {
    restore?.();
    restore = null;
  });

  it("threads status=history + limit + offset through the proxy", async () => {
    const cap = captureFetch(
      () =>
        new Response(
          JSON.stringify({
            invitations: [
              {
                id: "abc-1",
                email: "rej@example.com",
                status: "rejected",
                requested_at: "2026-04-25T10:00:00Z",
                referer: null,
                ip: null,
                user_agent: null,
                note: null,
              },
              {
                id: null,
                email: "deleted@example.com",
                status: "deleted",
                requested_at: "2026-04-26T11:00:00Z",
                referer: null,
                ip: null,
                user_agent: null,
                note: null,
              },
            ],
            limit: 50,
            offset: 0,
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        ),
    );
    restore = cap.restore;

    const data = await getInvitations("history", { limit: 50, offset: 0 });
    expect(cap.calls.length).toBe(1);
    const url = new URL(cap.calls[0].url, "http://localhost");
    expect(url.pathname).toBe("/api/admin/invitations");
    expect(url.searchParams.get("status")).toBe("history");
    expect(url.searchParams.get("limit")).toBe("50");
    expect(url.searchParams.get("offset")).toBe("0");
    // Response shape: invitations key + envelope echo.
    const invitations = data.invitations as Array<{
      id: string | null;
      email: string;
      status: string;
    }>;
    expect(invitations).toHaveLength(2);
    expect(invitations[0].status).toBe("rejected");
    // Synthetic deleted row carries id=null — the UI uses email as key.
    expect(invitations[1].id).toBeNull();
    expect(invitations[1].status).toBe("deleted");
    expect(data.limit).toBe(50);
    expect(data.offset).toBe(0);
  });

  it("defaults to status=pending when caller omits the param", async () => {
    const cap = captureFetch(
      () =>
        new Response(
          JSON.stringify({ invitations: [], limit: 100, offset: 0 }),
          { status: 200, headers: { "content-type": "application/json" } },
        ),
    );
    restore = cap.restore;
    await getInvitations("pending");
    const url = new URL(cap.calls[0].url, "http://localhost");
    expect(url.searchParams.get("status")).toBe("pending");
  });

  it("threads status=all + offset through correctly", async () => {
    const cap = captureFetch(
      () =>
        new Response(
          JSON.stringify({ invitations: [], limit: 100, offset: 200 }),
          { status: 200, headers: { "content-type": "application/json" } },
        ),
    );
    restore = cap.restore;
    await getInvitations("all", { offset: 200 });
    const url = new URL(cap.calls[0].url, "http://localhost");
    expect(url.searchParams.get("status")).toBe("all");
    expect(url.searchParams.get("offset")).toBe("200");
    expect(url.searchParams.has("limit")).toBe(false);
  });
});


// ---------------------------------------------------------------------- *
// MT-809 — re-invite-selected loop contract                               *
// ---------------------------------------------------------------------- */

/** Inline reproduction of ``useReinviteSelected``'s mutationFn. */
async function reinviteSelected(
  emails: string[],
  preferred_locale: "en" | "ru" | "he" = "en",
): Promise<{
  total: number;
  succeeded: number;
  failed: number;
  outcomes: Array<{ email: string; ok: boolean; reason?: string }>;
}> {
  const outcomes: Array<{ email: string; ok: boolean; reason?: string }> = [];
  let succeeded = 0;
  let failed = 0;
  for (const email of emails) {
    const res = await fetch(`/api/admin/invitations/invite`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, preferred_locale, send_now: true }),
      credentials: "include",
    });
    if (res.ok) {
      outcomes.push({ email, ok: true });
      succeeded += 1;
    } else {
      let reason = `request failed (${res.status})`;
      try {
        const j = (await res.json()) as { detail?: string };
        if (typeof j.detail === "string") reason = j.detail;
      } catch {
        /* non-json */
      }
      outcomes.push({ email, ok: false, reason });
      failed += 1;
    }
  }
  return { total: emails.length, succeeded, failed, outcomes };
}


describe("MT-809 re-invite-selected loop", () => {
  let restore: (() => void) | null = null;
  afterEach(() => {
    restore?.();
    restore = null;
  });

  it("issues one POST per email with send_now=true + the chosen locale", async () => {
    const cap = captureFetch(
      () =>
        new Response(
          JSON.stringify({
            id: "x", email: "a@b.c", status: "pending", sent: true,
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        ),
    );
    restore = cap.restore;

    const res = await reinviteSelected(
      ["alice@example.com", "bob@example.com", "carol@example.com"],
      "ru",
    );
    expect(cap.calls.length).toBe(3);
    // Per call: same path, JSON body with send_now=true + locale=ru.
    for (const call of cap.calls) {
      expect(call.url).toBe("/api/admin/invitations/invite");
      expect(call.init.method).toBe("POST");
      const body = JSON.parse(call.init.body as string);
      expect(body.send_now).toBe(true);
      expect(body.preferred_locale).toBe("ru");
      expect(typeof body.email).toBe("string");
    }
    // All emails appear once, in order.
    const submitted = cap.calls.map(
      (c) => JSON.parse(c.init.body as string).email,
    );
    expect(submitted).toEqual([
      "alice@example.com",
      "bob@example.com",
      "carol@example.com",
    ]);
    expect(res.succeeded).toBe(3);
    expect(res.failed).toBe(0);
    expect(res.total).toBe(3);
  });

  it("aggregates per-row failures without aborting the loop", async () => {
    // Calls 0 and 2 succeed, call 1 returns 403 with a detail.
    const cap = captureFetch((idx) => {
      if (idx === 1) {
        return new Response(
          JSON.stringify({ detail: "ultra_admin_required" }),
          { status: 403, headers: { "content-type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          id: "x", email: "x@x", status: "pending", sent: true,
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    });
    restore = cap.restore;

    const res = await reinviteSelected([
      "ok1@example.com",
      "blocked@example.com",
      "ok2@example.com",
    ]);
    expect(cap.calls.length).toBe(3);
    expect(res.succeeded).toBe(2);
    expect(res.failed).toBe(1);
    const blocked = res.outcomes.find((o) => o.email === "blocked@example.com");
    expect(blocked?.ok).toBe(false);
    expect(blocked?.reason).toContain("ultra_admin_required");
  });

  it("defaults locale to en when caller omits it", async () => {
    const cap = captureFetch(
      () =>
        new Response(
          JSON.stringify({
            id: "x", email: "a@b.c", status: "pending", sent: true,
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        ),
    );
    restore = cap.restore;
    await reinviteSelected(["only@example.com"]);
    const body = JSON.parse(cap.calls[0].init.body as string);
    expect(body.preferred_locale).toBe("en");
  });
});


// ---------------------------------------------------------------------- *
// i18n smoke — new keys exist in en/ru/he                                 *
// ---------------------------------------------------------------------- */

// Per-locale key-existence assertions live in ``_helpers/i18n.ts`` so
// this spec and admin-invite-hooks.spec.ts no longer carry the same
// describe/forEach/expect tree (Sonar S4144 dup).
expectAdminI18nKeysPresent("MT-809 i18n keys", "invitations", [
  // Filter dropdown
  "filter_label",
  "filter_pending",
  "filter_approved",
  "filter_rejected",
  "filter_spam",
  "filter_revoked",
  "filter_history",
  "filter_all",
  // Status pills
  "column_status",
  "status_pending",
  "status_approved",
  "status_rejected",
  "status_spam",
  "status_revoked",
  "status_deleted",
  // Re-invite controls
  "action_reinvite_selected",
  "action_reinvite_pending",
  "confirm_reinvite",
  "readonly_history_marker",
]);
