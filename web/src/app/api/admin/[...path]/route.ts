/* MT-19 — admin API catch-all proxy.
 *
 * Forwards every `/api/admin/<path>` request to the FastAPI
 * `/admin/<path>` endpoint, threading the browser's `hireex-session`
 * cookie + the original method/body. The backend's
 * `Depends(require_admin)` mount is what actually gates access — the
 * proxy is just a same-origin tunnel so the browser fetch hits the
 * Next host (the frontend never sees the API host directly).
 *
 * MT-808: extended to forward `multipart/form-data` bodies. The CSV
 * bulk-invite endpoint sends a `File` blob; reading that as `text()`
 * would corrupt the multipart boundary and trash the upload. For
 * multipart we forward the raw `req.body` `ReadableStream` and pass
 * the original `content-type` header (boundary lives there). The
 * Edge Fetch API requires `duplex: "half"` whenever the body is a
 * stream — without it the runtime rejects the request.
 *
 * MT-43 follow-up: forward upstream `Set-Cookie` headers back to the
 * browser. The impersonation flow (POST /admin/users/{uid}/impersonate)
 * lands the `hireex-impersonate` cookie via FastAPI's `response.set_cookie`;
 * before this fix the proxy minted a fresh `NextResponse(body, …)` that
 * only echoed `content-type` + `cache-control`, silently dropping the
 * Set-Cookie header. Result: the cookie never reached the document jar,
 * and the post-POST `window.location.href = "/"` reload re-rendered as
 * the real actor. "Nothing happens" matched exactly. We now copy every
 * Set-Cookie line via `headers.append()` (multi-cookie safe — the Edge
 * Fetch response exposes them via `getSetCookie()`).
 */

import type { NextRequest } from "next/server";
import { NextResponse } from "next/server";

export const runtime = "edge";
export const dynamic = "force-dynamic";

const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE ?? "http://127.0.0.1:8000";

// `RequestInit` from the lib.dom types does not include `duplex`, even
// though the Edge runtime + every recent browser require it for
// streaming bodies. This minimal extension keeps strict TS happy.
type ForwardInit = RequestInit & { duplex?: "half" };

async function forward(req: NextRequest, segments: string[]): Promise<NextResponse> {
  const cookie = req.headers.get("cookie") ?? "";
  const url = new URL(req.url);
  const target =
    `${API_BASE}/admin/${segments.join("/")}${url.search}`;
  const contentType = req.headers.get("content-type") ?? "application/json";
  const init: ForwardInit = {
    method: req.method,
    headers: {
      cookie,
      "content-type": contentType,
    },
    cache: "no-store",
    redirect: "manual",
  };
  if (req.method !== "GET" && req.method !== "HEAD") {
    if (contentType.startsWith("multipart/")) {
      // Stream the raw body through so the multipart boundary survives.
      // `req.body` is a `ReadableStream` (Edge runtime); `duplex: "half"`
      // is mandatory for stream bodies in Fetch.
      init.body = req.body;
      init.duplex = "half";
    } else {
      init.body = await req.text();
    }
  }
  let upstream: Response;
  try {
    upstream = await fetch(target, init as RequestInit);
  } catch {
    return NextResponse.json({ detail: "admin_upstream_unreachable" }, {
      status: 502,
      headers: { "cache-control": "no-store" },
    });
  }
  const body = await upstream.text();
  const responseHeaders = new Headers({
    "content-type":
      upstream.headers.get("content-type") ?? "application/json",
    "cache-control": "no-store",
  });
  // MT-43: forward every Set-Cookie line so the impersonation cookie
  // (and any future cookie a backend admin route sets) actually lands
  // in the browser jar. ``getSetCookie`` returns each line separately
  // so multi-cookie responses survive Headers' value-folding rules.
  for (const setCookie of upstream.headers.getSetCookie()) {
    responseHeaders.append("set-cookie", setCookie);
  }
  return new NextResponse(body, {
    status: upstream.status,
    headers: responseHeaders,
  });
}

type RouteCtx = { params: Promise<{ path: string[] }> };

export async function GET(req: NextRequest, ctx: RouteCtx): Promise<NextResponse> {
  const { path } = await ctx.params;
  return forward(req, path);
}

export async function POST(req: NextRequest, ctx: RouteCtx): Promise<NextResponse> {
  const { path } = await ctx.params;
  return forward(req, path);
}

export async function DELETE(req: NextRequest, ctx: RouteCtx): Promise<NextResponse> {
  const { path } = await ctx.params;
  return forward(req, path);
}

export async function PATCH(req: NextRequest, ctx: RouteCtx): Promise<NextResponse> {
  const { path } = await ctx.params;
  return forward(req, path);
}
