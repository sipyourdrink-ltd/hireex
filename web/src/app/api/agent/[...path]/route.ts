/* MT-934 — agent API same-origin proxy.
 *
 * The browser's `web/src/lib/agent/api.ts` fetch wrapper used to bolt
 * straight onto `${NEXT_PUBLIC_API_BASE}/agent/...` cross-origin
 * (api.example.com). That path failed two ways at once on prod:
 *
 *   1. The fetch was issued without `credentials: "include"`, so the
 *      browser dropped the `hireex-session` cookie on the cross-
 *      origin request → backend `get_current_user` saw no session →
 *      401 → the page's `AgentErrorBanner` redirected to /login.
 *      User was logged in, /agent/overview kept bouncing them out.
 *
 *   2. Even with `credentials: "include"`, the prod cookie ships
 *      under the `__Host-hireex-session` name, which the browser
 *      hard-locks to the EXACT host that set it (app.example.com).
 *      A cross-origin call to api.example.com therefore never sees the
 *      cookie regardless of the credentials flag.
 *
 * Routing the agent surface through this same-origin proxy mirrors
 * what `/api/admin/[...path]` and `/api/auth/me` already do: the
 * browser fetch hits the Next host and the cookie attaches naturally;
 * the proxy forwards the cookie to the FastAPI backend over the
 * private network. Set-Cookie headers from the upstream are forwarded
 * back via `getSetCookie()` so any future agent route that mints a
 * cookie keeps working without another follow-up.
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

async function forward(
  req: NextRequest,
  segments: string[],
): Promise<NextResponse> {
  const cookie = req.headers.get("cookie") ?? "";
  const url = new URL(req.url);
  const target = `${API_BASE}/agent/${segments.join("/")}${url.search}`;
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
    return NextResponse.json(
      { detail: "agent_upstream_unreachable" },
      { status: 502, headers: { "cache-control": "no-store" } },
    );
  }
  const body = await upstream.text();
  const responseHeaders = new Headers({
    "content-type":
      upstream.headers.get("content-type") ?? "application/json",
    "cache-control": "no-store",
  });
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

export async function PUT(req: NextRequest, ctx: RouteCtx): Promise<NextResponse> {
  const { path } = await ctx.params;
  return forward(req, path);
}
