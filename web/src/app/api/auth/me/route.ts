/* Tiny proxy that forwards the browser cookie to backend
 * `GET /auth/session` and returns the JSON body verbatim. Used by the
 * edge middleware (`web/middleware.ts`) and the `useCurrentUser` hook
 * so both share a single contract. The proxy never echoes any
 * `Set-Cookie` from the backend (none is expected on the session
 * endpoint anyway) and never returns the GoTrue access token. */

import type { NextRequest } from "next/server";
import { NextResponse } from "next/server";

export const runtime = "edge";
export const dynamic = "force-dynamic";

const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE ?? "http://127.0.0.1:8000";

export async function GET(req: NextRequest): Promise<NextResponse> {
  const cookie = req.headers.get("cookie") ?? "";
  let upstream: Response;
  try {
    upstream = await fetch(`${API_BASE}/auth/session`, {
      method: "GET",
      headers: { cookie },
      cache: "no-store",
      // Do not propagate redirects: a 302 from the backend means the
      // session is invalid; surface that as a 401 to the caller.
      redirect: "manual",
    });
  } catch {
    return NextResponse.json({ detail: "auth_upstream_unreachable" }, {
      status: 502,
      headers: { "cache-control": "no-store" },
    });
  }

  if (!upstream.ok) {
    // MT-505: forward the MT-69 ``x-auth-result`` marker so the edge
    // middleware (and useCurrentUser via the SDK) can distinguish a
    // definitive 401 (cookie should be cleared) from a transient one
    // (cookie should survive). Pre-fix the marker was silently
    // dropped at the proxy boundary so users sat in a "logged out per
    // backend, cookie still present per browser" zombie state until
    // the JWT expired naturally.
    const responseHeaders: Record<string, string> = {
      "cache-control": "no-store",
    };
    const authResult = upstream.headers.get("x-auth-result");
    if (authResult) {
      responseHeaders["x-auth-result"] = authResult;
    }
    return NextResponse.json(
      { detail: "unauthorised" },
      {
        status: upstream.status === 401 ? 401 : upstream.status,
        headers: responseHeaders,
      },
    );
  }

  const body = await upstream.text();
  return new NextResponse(body, {
    status: 200,
    headers: {
      "content-type":
        upstream.headers.get("content-type") ?? "application/json",
      "cache-control": "no-store",
    },
  });
}
