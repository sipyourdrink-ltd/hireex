/* MT-803 — triage API catch-all proxy.
 *
 * Forwards every `/api/triage/<path>` request to the FastAPI
 * `/triage/<path>` endpoint, threading the browser's `hireex-session`
 * cookie + the original method/body. The backend's `auth_dep`
 * mount is what actually gates access — the proxy is just a
 * same-origin tunnel so the browser fetch hits the Next host. */

import type { NextRequest } from "next/server";
import { NextResponse } from "next/server";

export const runtime = "edge";
export const dynamic = "force-dynamic";

const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE ?? "http://127.0.0.1:8000";

async function forward(req: NextRequest, segments: string[]): Promise<NextResponse> {
  const cookie = req.headers.get("cookie") ?? "";
  const url = new URL(req.url);
  const target = `${API_BASE}/triage/${segments.join("/")}${url.search}`;
  const init: RequestInit = {
    method: req.method,
    headers: {
      cookie,
      "content-type": req.headers.get("content-type") ?? "application/json",
    },
    cache: "no-store",
    redirect: "manual",
  };
  if (req.method !== "GET" && req.method !== "HEAD") {
    init.body = await req.text();
  }
  let upstream: Response;
  try {
    upstream = await fetch(target, init);
  } catch {
    return NextResponse.json({ detail: "triage_upstream_unreachable" }, {
      status: 502,
      headers: { "cache-control": "no-store" },
    });
  }
  const body = await upstream.text();
  return new NextResponse(body, {
    status: upstream.status,
    headers: {
      "content-type":
        upstream.headers.get("content-type") ?? "application/json",
      "cache-control": "no-store",
    },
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
