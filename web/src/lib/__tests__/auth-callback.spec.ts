/* MT-700 + MT-700 (status acceptance) — auth/callback proxy contract.
 *
 * Background (commit 9469c41 + 4fd457a):
 *   FastAPI /auth/callback used to emit 302 (Found) for the success
 *   redirect; commit 18f15ac switched to 303 (See Other) per RFC 7231
 *   §6.4.4. The Next.js proxy at web/src/app/auth/callback/route.ts
 *   was hardcoded to ``upstream.status === 302`` and started
 *   classifying every successful login as "We couldn't finish that"
 *   → /login bounce.
 *
 *   Fix: accept BOTH 302 and 303, plus any 2xx for safety.
 *
 * This spec runs the EXACT shape of the proxy's POST handler against
 * a stubbed upstream fetch and pins the four status acceptance
 * outcomes the bug-fix shaped:
 *
 *   - 302  → mirror redirect + session cookie
 *   - 303  → mirror redirect + session cookie  (the regression that broke)
 *   - 2xx  → mirror redirect + session cookie  (safety net)
 *   - 401  → /login?error=link_expired
 *   - 403  → /login?error=invalid_state
 *   - 500  → /login?error=unknown
 *
 * The route imports next/server's NextResponse + NextRequest; we
 * stub them with the minimum the handler reads.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";


// ---------------------------------------------------------------------- *
// next/server shim — minimal NextRequest / NextResponse facade.          *
// ---------------------------------------------------------------------- */
class FakeNextRequest {
  public nextUrl: URL;
  public url: string;
  private _headers: Headers;
  private _bodyText: string;

  constructor(
    rawUrl: string,
    {
      headers = {},
      body = "state=abc",
    }: { headers?: Record<string, string>; body?: string } = {},
  ) {
    this.nextUrl = new URL(rawUrl);
    this.url = rawUrl;
    this._headers = new Headers(headers);
    this._bodyText = body;
  }

  get headers(): Headers {
    return this._headers;
  }

  async text(): Promise<string> {
    return this._bodyText;
  }
}

class FakeNextResponse {
  public status: number;
  public headers: Headers;
  private _body: string | null;

  constructor(body: string | null = null, init?: ResponseInit) {
    this._body = body;
    this.status = init?.status ?? 200;
    this.headers = new Headers(init?.headers ?? {});
  }

  async text(): Promise<string> {
    return this._body ?? "";
  }
}

vi.mock("next/server", () => ({
  NextResponse: FakeNextResponse,
}));


// ---------------------------------------------------------------------- *
// Helper: stub fetch with a sequence of upstream responses.              *
// ---------------------------------------------------------------------- */
function stubFetch(upstreamResponse: Response): typeof fetch {
  return vi.fn(async () => upstreamResponse) as unknown as typeof fetch;
}


// ---------------------------------------------------------------------- *
// Real test imports — must run AFTER vi.mock("next/server", ...).        *
// ---------------------------------------------------------------------- */
async function loadRoute(): Promise<typeof import("../../app/auth/callback/route")> {
  return await import("../../app/auth/callback/route");
}


/* ---------------------------------------------------------------------- *
 * Boilerplate consolidator — one helper for the success branches.        *
 *                                                                         *
 * Sonar S4144 flagged 24 + 21 duplicate-token lines across the 302/303/  *
 * 2xx success cases. Each test was building a near-identical              *
 * ``new Response(null, { status, headers: { set-cookie, location }})`` + *
 * ``stubFetch`` + ``loadRoute`` + ``new FakeNextRequest`` chain. The      *
 * helper preserves every assertion the original tests made (status        *
 * mirroring, location header, set-cookie passthrough); only the           *
 * parameterised inputs (status code + cookie value) move into the call.  *
 * ---------------------------------------------------------------------- */
async function postWithUpstream(args: {
  status: number;
  setCookie: string;
  location?: string;
  callbackUrl?: string;
  extraHeaders?: Record<string, string>;
}): Promise<{ status: number; location: string | null; setCookies: string }> {
  const headers: Record<string, string> = {
    "set-cookie": args.setCookie,
    ...(args.location ? { location: args.location } : {}),
    ...(args.extraHeaders ?? {}),
  };
  global.fetch = stubFetch(new Response(null, { status: args.status, headers }));
  const { POST } = await loadRoute();
  const req = new FakeNextRequest(
    args.callbackUrl ?? "https://app.test/auth/callback?token=t&type=magiclink",
  );
  const res = await POST(req as unknown as Parameters<typeof POST>[0]);
  return {
    status: res.status,
    location: res.headers.get("location"),
    setCookies: res.headers.get("set-cookie") ?? "",
  };
}


describe("auth/callback proxy POST status acceptance", () => {
  const ORIGINAL_FETCH = global.fetch;

  beforeEach(() => {
    process.env.NEXT_PUBLIC_API_BASE = "http://api.test";
    process.env.NEXT_PUBLIC_APP_ORIGIN = "https://app.test";
    Object.defineProperty(process.env, "NODE_ENV", { value: "test", configurable: true });
  });

  afterEach(() => {
    global.fetch = ORIGINAL_FETCH;
    vi.clearAllMocks();
  });

  it("accepts 302 and mirrors session cookie + redirect target", async () => {
    const out = await postWithUpstream({
      status: 302,
      setCookie: "hireex-session=jwt-302; HttpOnly; SameSite=Lax",
      location: "/onboarding",
    });
    expect(out.status).toBe(302);
    // The redirect target rides through.
    expect(out.location).toBe("/onboarding");
    // Session cookie is mirrored back to the browser.
    expect(out.setCookies).toContain("hireex-session=jwt-302");
  });

  it("MT-700 — accepts 303 and mirrors session cookie + redirect", async () => {
    // The exact regression: FastAPI moved 302 → 303 in 18f15ac and
    // this branch silently broke before commit 9469c41. The test
    // anchors the fix.
    const out = await postWithUpstream({
      status: 303,
      setCookie: "hireex-session=jwt-303; HttpOnly; SameSite=Lax",
      location: "/onboarding",
    });
    expect(out.status).toBe(302);
    expect(out.location).toBe("/onboarding");
    expect(out.setCookies).toContain("hireex-session=jwt-303");
  });

  it("accepts a 2xx upstream as safety net (mirrors cookie + redirect)", async () => {
    // The proxy treats any 2xx as success; some FastAPI versions /
    // proxies in the chain might shape the success body differently.
    const out = await postWithUpstream({
      status: 200,
      setCookie: "hireex-session=jwt-2xx; HttpOnly; SameSite=Lax",
      location: "/onboarding",
    });
    expect(out.status).toBe(302);
    expect(out.setCookies).toContain("hireex-session=jwt-2xx");
  });

  it("4xx 401 surfaces /login?error=link_expired", async () => {
    const upstream = new Response("Invalid or expired link.", {
      status: 401,
      headers: { "content-type": "text/plain" },
    });
    global.fetch = stubFetch(upstream);

    const { POST } = await loadRoute();
    const req = new FakeNextRequest(
      "https://app.test/auth/callback?token=stale&type=magiclink",
    );
    const res = (await POST(req as unknown as Parameters<typeof POST>[0]));

    expect(res.status).toBe(302);
    expect(res.headers.get("location")).toBe("/login?error=link_expired");
  });

  it("4xx 403 surfaces /login?error=invalid_state", async () => {
    const upstream = new Response("State cookie missing.", {
      status: 403,
    });
    global.fetch = stubFetch(upstream);

    const { POST } = await loadRoute();
    const req = new FakeNextRequest(
      "https://app.test/auth/callback?token=t&type=magiclink",
    );
    const res = (await POST(req as unknown as Parameters<typeof POST>[0]));

    expect(res.status).toBe(302);
    expect(res.headers.get("location")).toBe("/login?error=invalid_state");
  });

  it("5xx upstream surfaces /login?error=unknown", async () => {
    const upstream = new Response("boom", { status: 500 });
    global.fetch = stubFetch(upstream);

    const { POST } = await loadRoute();
    const req = new FakeNextRequest(
      "https://app.test/auth/callback?token=t&type=magiclink",
    );
    const res = (await POST(req as unknown as Parameters<typeof POST>[0]));

    expect(res.status).toBe(302);
    expect(res.headers.get("location")).toBe("/login?error=unknown");
  });

  it("missing token short-circuits to /login?error=link_expired", async () => {
    // No fetch should fire — the handler returns before contacting the API.
    let called = false;
    global.fetch = (async () => {
      called = true;
      return new Response(null, { status: 200 });
    }) as unknown as typeof fetch;

    const { POST } = await loadRoute();
    const req = new FakeNextRequest(
      "https://app.test/auth/callback?type=magiclink",
    );
    const res = (await POST(req as unknown as Parameters<typeof POST>[0]));

    expect(res.status).toBe(302);
    expect(res.headers.get("location")).toBe("/login?error=link_expired");
    expect(called).toBe(false);
  });

  it("transport error surfaces /login?error=unknown", async () => {
    global.fetch = (async () => {
      throw new TypeError("network down");
    }) as unknown as typeof fetch;

    const { POST } = await loadRoute();
    const req = new FakeNextRequest(
      "https://app.test/auth/callback?token=t&type=magiclink",
    );
    const res = (await POST(req as unknown as Parameters<typeof POST>[0]));

    expect(res.status).toBe(302);
    expect(res.headers.get("location")).toBe("/login?error=unknown");
  });

  it("rejects upstream with no session cookie — /login?error=cookie_invalid", async () => {
    // 303 success status but no session cookie in the response.
    const upstream = new Response(null, {
      status: 303,
      headers: { location: "/onboarding" },
    });
    global.fetch = stubFetch(upstream);

    const { POST } = await loadRoute();
    const req = new FakeNextRequest(
      "https://app.test/auth/callback?token=t&type=magiclink",
    );
    const res = (await POST(req as unknown as Parameters<typeof POST>[0]));

    expect(res.status).toBe(302);
    expect(res.headers.get("location")).toBe("/login?error=cookie_invalid");
  });
});
