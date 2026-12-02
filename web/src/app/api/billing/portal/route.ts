/* MT-09: Next.js proxy → backend `POST /billing/portal`. Same shape as
 * the /api/billing/checkout proxy — cookie forwarded, body verbatim. */

import type { NextRequest } from "next/server";
import { NextResponse } from "next/server";

export const runtime = "edge";
export const dynamic = "force-dynamic";

const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE ?? "http://127.0.0.1:8000";

export async function POST(req: NextRequest): Promise<NextResponse> {
  const cookie = req.headers.get("cookie") ?? "";
  const body = await req.text();
  let upstream: Response;
  try {
    upstream = await fetch(`${API_BASE}/billing/portal`, {
      method: "POST",
      headers: { cookie, "content-type": "application/json" },
      body,
      cache: "no-store",
      redirect: "manual",
    });
  } catch {
    return NextResponse.json(
      { detail: "billing_upstream_unreachable" },
      { status: 502, headers: { "cache-control": "no-store" } },
    );
  }
  const text = await upstream.text();
  return new NextResponse(text, {
    status: upstream.status,
    headers: {
      "content-type":
        upstream.headers.get("content-type") ?? "application/json",
      "cache-control": "no-store",
    },
  });
}
