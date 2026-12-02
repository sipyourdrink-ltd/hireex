/* Proxy POST to backend `/auth/logout`. Forwards the cookie so the
 * backend can invalidate the matching `user_sessions` row, and mirrors
 * any expiring `Set-Cookie` headers it returns onto the client
 * response. Edge runtime so it shares a fast path with the middleware
 * and `me` proxy.
 *
 * The backend currently has no `/auth/logout` route (the JWT lives in
 * GoTrue and the cookie is the only client-side handle), so this
 * proxy ALSO clears `hireex-session` itself before responding.
 * Without that fallback, sign-out would 404 upstream, the cookie
 * would survive in the browser, the next protected nav would
 * re-validate the still-live JWT against `/auth/session`, and the
 * user would be silently signed back in. */

import type { NextRequest } from "next/server";
import { NextResponse } from "next/server";

export const runtime = "edge";
export const dynamic = "force-dynamic";

const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE ?? "http://127.0.0.1:8000";

const SESSION_COOKIE = "hireex-session";
const IS_PROD = process.env.NODE_ENV === "production";

/** Force-expire the session cookie on the client. Belt-and-braces:
 *  the backend MAY emit its own Set-Cookie, but we cannot rely on it
 *  while no `/auth/logout` route exists. */
function clearSessionCookie(res: NextResponse): void {
  res.cookies.set({
    name: SESSION_COOKIE,
    value: "",
    path: "/",
    httpOnly: true,
    sameSite: "lax",
    secure: IS_PROD,
    // Optional parent-domain scope (e.g. ".example.com"); unset → host-only.
    domain: process.env.HIREEX_COOKIE_DOMAIN?.trim() || undefined,
    maxAge: 0,
  });
}

export async function POST(req: NextRequest): Promise<NextResponse> {
  const cookie = req.headers.get("cookie") ?? "";

  let upstream: Response | null = null;
  try {
    upstream = await fetch(`${API_BASE}/auth/logout`, {
      method: "POST",
      headers: { cookie },
      cache: "no-store",
      redirect: "manual",
    });
  } catch {
    // Upstream unreachable — fall through and still clear the cookie
    // below so sign-out is local-side effective.
  }

  const res = new NextResponse(null, {
    status: 204,
    headers: { "cache-control": "no-store" },
  });

  // Mirror every backend `Set-Cookie` (typically an empty
  // hireex-session with Max-Age=0).
  if (upstream) {
    const setCookies = (upstream.headers as Headers & {
      getSetCookie?: () => string[];
    }).getSetCookie?.();
    if (setCookies && setCookies.length > 0) {
      for (const c of setCookies) res.headers.append("set-cookie", c);
    } else {
      const single = upstream.headers.get("set-cookie");
      if (single) res.headers.append("set-cookie", single);
    }
  }
  clearSessionCookie(res);

  return res;
}
