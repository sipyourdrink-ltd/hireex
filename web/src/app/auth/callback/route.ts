/* Magic-link callback proxy (MT-05 §3, MT-66 anti-prefetch, MT-371 URL flow).
 *
 * Full prod URL flow (verified against GoTrue v2.188.1 source +
 * the reverse-proxy config of the original deployment, 2026-04-26):
 *
 *   1. User taps the button in the magic-link email.
 *      URL = ``https://app.example.com/auth/callback?token=<hash>
 *            &type=magiclink&redirect_to=<safe-next>``
 *      The branded HTML template at
 *      ``web/public/email-templates/magic_link.html`` constructs this URL
 *      directly from ``{{ .SiteURL }}/auth/callback?token={{ .TokenHash }}
 *      &type=magiclink&redirect_to={{ .RedirectTo }}`` — bypassing
 *      ``{{ .ConfirmationURL }}`` because ``MagicLinkMail()`` in v2.188.1
 *      reads ``URLPaths.Recovery`` (NOT ``URLPaths.MagicLink``) and would
 *      otherwise root the link at ``API_EXTERNAL_URL``
 *      (``api.example.com/auth``) — wrong origin for our proxy chain.
 *
 *   2. Caddy on ``app.example.com`` reverse_proxies → ``web:3000``
 *      (Next.js 16 standalone). ``api.example.com`` is NOT involved at
 *      this hop. The reverse proxy routes ALL
 *      ``/auth/*`` on api.example.com → ``api:8000`` (FastAPI), NOT to
 *      GoTrue — earlier ``handle_path /auth/* → auth:9999`` was found
 *      to 404 ``/auth/login`` and was reverted. ``deploy/vps/Caddyfile.fragment``
 *      mirrors that (single-block) shape and is the reference.
 *
 *   3. Next.js ``web/middleware.ts`` allowlist short-circuits
 *      ``/auth/callback`` past the auth gate AND past
 *      ``intlMiddleware`` so a non-default locale cookie cannot append a
 *      ``/<locale>/auth/callback`` redirect hop (next-intl with
 *      ``localePrefix:'as-needed'`` will redirect cookie-locale visitors
 *      from an unprefixed URL otherwise — see closed MT-371).
 *
 *   4. Next.js ``GET /auth/callback`` handler below proxies to
 *      ``${API_BASE}/auth/callback`` (FastAPI inside the deploy_hireex
 *      docker network). FastAPI returns the Continue-button HTML +
 *      stamps the ``__hx_state`` cookie scoped to ``/auth/callback``.
 *      We mirror status, headers, body and ``Set-Cookie`` 1:1 so the
 *      browser sees the cookie attached to ``app.example.com`` (NOT
 *      ``api.example.com``).
 *
 *   5. Browser renders the page. The form action is the relative path
 *      ``/auth/callback?token=...`` so on Continue tap the POST
 *      resolves to ``https://app.example.com/auth/callback?...`` —
 *      same origin, ``__hx_state`` cookie is sent.
 *
 *   6. Next.js ``POST /auth/callback`` proxies to FastAPI POST. FastAPI
 *      double-submit-checks ``state`` form field vs. ``__hx_state``
 *      cookie, calls GoTrue ``/verify``, on success sets
 *      ``hireex-session`` (or ``__Host-hireex-session``) cookie with
 *      ``Domain=.example.com`` (where applicable) and 303s to
 *      ``${HIREEX_PUBLIC_ORIGIN}/onboarding``. We mirror the
 *      ``Set-Cookie`` + redirect target back to the browser.
 *
 *   7. Browser follows the 303 to ``https://app.example.com/onboarding``.
 *      ``Domain=.example.com`` makes the session cookie visible
 *      immediately on this navigation; ``web/middleware.ts`` reads it,
 *      verifies the JWT on the edge (HS256) and lets the request
 *      through.
 *
 * Email-scanner prefetch (Gmail / M365 SafeLinks / Proofpoint) GETs
 * the URL once for previews; the GET path is idempotent and never
 * consumes the one-shot token (only POST does), so the human still
 * has a working link after the scanner has touched it.
 *
 * Cookie-attribute audit only fires on the POST path (the only path
 * where a session cookie should appear). On GET we simply forward
 * whatever cookies FastAPI emits without inspection — the state cookie
 * is HttpOnly + SameSite=Lax already.
 */

import type { NextRequest } from "next/server";
import { NextResponse } from "next/server";

export const runtime = "edge";
export const dynamic = "force-dynamic";

const IS_PROD = process.env.NODE_ENV === "production";

// MT-509-fix: NEXT_PUBLIC_API_BASE MUST be baked at build time when
// NODE_ENV=production. The Dockerfile build arg inlines the operator's
// API origin (e.g. ``https://api.example.com``) into the bundle; if the bake is skipped
// (forgotten ``--build-arg``, or a broken cache layer) the proxy
// silently falls back to localhost and 100 % of magic-link logins
// dead-end on the operator's laptop. Fail loud at module-load instead.
const API_BASE_RAW = process.env.NEXT_PUBLIC_API_BASE;
if (IS_PROD && (!API_BASE_RAW || /\blocalhost\b|127\.0\.0\.1/.test(API_BASE_RAW))) {
  // Edge runtime evaluates this once at first invocation, so the throw
  // surfaces on the first request — caught by the auth-flow-smoke job
  // within minutes of a bad deploy.
  throw new Error(
    "NEXT_PUBLIC_API_BASE must be set to a non-localhost origin in production "
    + `(got ${API_BASE_RAW ?? "<unset>"}). Bake it via web/Dockerfile + `
    + ".github/workflows/docker.yml build-args.",
  );
}
const API_BASE = API_BASE_RAW ?? "http://127.0.0.1:8000";

const SAFE_NEXT = /^\/[^/\\]/;

/**
 * MT-504: extract a safe path from either a relative path
 * (``/account/billing``) or an absolute URL whose origin matches
 * ``NEXT_PUBLIC_APP_ORIGIN`` (``https://app.example.com/account/billing``).
 *
 * FastAPI's ``RedirectResponse(url=f"{public_origin}{target_path}")``
 * stamps the absolute URL into the Location header, so a strict
 * ``SAFE_NEXT.test(...)`` against a same-origin absolute URL would
 * reject every legitimate redirect — that was the second half of the
 * MT-504 bug. Returns the path component when valid, ``null``
 * otherwise (caller falls back to ``/``).
 */
function _resolveSafeNext(raw: string): string | null {
  if (!raw) return null;
  if (SAFE_NEXT.test(raw)) return raw;
  // Absolute URL — only accept when the origin matches the deploy.
  try {
    const u = new URL(raw);
    const allowedOrigin =
      process.env.NEXT_PUBLIC_APP_ORIGIN
      ?? process.env.NEXT_PUBLIC_SITE_URL
      ?? "";
    if (allowedOrigin && u.origin === new URL(allowedOrigin).origin) {
      const path = u.pathname + u.search + u.hash;
      if (SAFE_NEXT.test(path)) return path;
    }
  } catch {
    return null;
  }
  return null;
}

function attrPresent(cookie: string, attr: string): boolean {
  return new RegExp(`(?:^|;\\s*)${attr}(?:=|;|$)`, "i").test(cookie);
}

function sameSiteLax(cookie: string): boolean {
  // P1-cookie: the canonical SameSite value for the magic-link flow is
  // ``Lax``. Strict would block the cross-site POST in some clients;
  // None requires Secure + opens CSRF — neither is acceptable here.
  return /(?:^|;\s*)SameSite=Lax(?:;|$)/i.test(cookie);
}

function isHireexSessionValid(cookie: string): boolean {
  // Accept both the bare ``hireex-session=`` and the host-only
  // ``__Host-hireex-session=`` prefixed name.
  if (!/^\s*(__Host-)?hireex-session=/i.test(cookie)) return false;
  if (!attrPresent(cookie, "HttpOnly")) return false;
  if (!sameSiteLax(cookie)) return false;
  // P1-cookie: Secure required on every prod path. The browser silently
  // drops a non-Secure ``__Host-`` cookie even on http://localhost, so
  // when the prefix is present we require Secure unconditionally —
  // it's the only valid shape for that name.
  const isHostPrefixed = /^\s*__Host-hireex-session=/i.test(cookie);
  if (isHostPrefixed && !attrPresent(cookie, "Secure")) return false;
  if (IS_PROD && !attrPresent(cookie, "Secure")) return false;
  // ``__Host-`` forbids Domain; the legacy bare name on a domain-scoped
  // prod deploy MUST carry Domain. Mismatches drop the cookie silently
  // — refuse to mirror it so the user gets a clean "cookie_invalid"
  // bounce instead of a phantom-session loop.
  if (isHostPrefixed && attrPresent(cookie, "Domain")) return false;
  if (
    IS_PROD
    && !isHostPrefixed
    && !attrPresent(cookie, "Domain")
  ) {
    return false;
  }
  return true;
}

/**
 * Build a same-origin redirect from a relative path.
 *
 * MT-661 (P0): the previous implementation used ``new URL(path, req.url)``
 * which, in Next.js 16 Edge runtime under ``next start`` (NOT standalone),
 * leaks the listening hostname (``localhost:3000``) into the absolute
 * ``Location`` header instead of honouring the ``Host`` header from the
 * reverse-proxy chain. Symptom: tap-Continue → 302
 * ``Location: https://localhost:3000/login?error=...`` → user dead-ends
 * on a host they can't reach.
 *
 * ``NextResponse.redirect()`` requires an absolute URL (Next throws
 * otherwise), AND ``req.nextUrl.origin`` shares the same Edge-runtime
 * derivation as ``req.url`` so it is not safely reusable here. We
 * sidestep the helper and stamp a relative ``Location`` header
 * directly — RFC 7231 §7.1.2 explicitly allows a relative-reference
 * URI in ``Location``, and every mainstream browser resolves it
 * against the request URL. The ``_req`` parameter is retained for
 * symmetry with the call sites (kept for future telemetry hooks);
 * the leading underscore satisfies the no-unused-vars lint.
 */
function redirectTo(_req: NextRequest, path: string): NextResponse {
  // Refuse anything that doesn't look like a same-origin path. Defends
  // against a future caller passing an absolute URL by accident; the
  // browser would happily follow ``https://evil.example`` if we let
  // it through. ``SAFE_NEXT`` rejects ``//``, ``\``, and any non-leading-
  // slash input.
  const safe = SAFE_NEXT.test(path) ? path : "/";
  return new NextResponse(null, {
    status: 302,
    headers: {
      location: safe,
      "cache-control": "no-store",
    },
  });
}

function getSetCookies(headers: Headers): string[] {
  const h = headers as Headers & { getSetCookie?: () => string[] };
  if (h.getSetCookie) return h.getSetCookie();
  const single = headers.get("set-cookie");
  return single ? [single] : [];
}

/* ------------------------------------------------------------------ */
/* GET — render the Continue gate                                     */
/* ------------------------------------------------------------------ */
export async function GET(req: NextRequest): Promise<NextResponse> {
  const token = req.nextUrl.searchParams.get("token");
  if (!token) return redirectTo(req, "/login?error=link_expired");

  const upstreamUrl = new URL(`${API_BASE}/auth/callback`);
  // Forward every query param verbatim — token / type / redirect_to.
  req.nextUrl.searchParams.forEach((v, k) => {
    upstreamUrl.searchParams.set(k, v);
  });

  let upstream: Response;
  try {
    upstream = await fetch(upstreamUrl.toString(), {
      method: "GET",
      cache: "no-store",
      redirect: "manual",
      // Forward the cookie header so a returning visitor's existing
      // ``__hx_state`` is honoured. FastAPI does not require it on GET
      // (it stamps a fresh one), but this keeps the proxy transparent.
      headers: { cookie: req.headers.get("cookie") ?? "" },
    });
  } catch {
    return redirectTo(req, "/login?error=unknown");
  }

  // Pipe the FastAPI response back to the browser: HTML body + state
  // cookie + content-type.
  const body = await upstream.text();
  const res = new NextResponse(body, { status: upstream.status });
  const ct = upstream.headers.get("content-type");
  if (ct) res.headers.set("content-type", ct);
  // Mirror cache-control / robots so the gate page is never cached.
  const cc = upstream.headers.get("cache-control");
  if (cc) res.headers.set("cache-control", cc);
  const robots = upstream.headers.get("x-robots-tag");
  if (robots) res.headers.set("x-robots-tag", robots);
  for (const c of getSetCookies(upstream.headers)) {
    res.headers.append("set-cookie", c);
  }
  return res;
}

/* ------------------------------------------------------------------ */
/* POST — verify the token, set session cookie, redirect              */
/* ------------------------------------------------------------------ */
export async function POST(req: NextRequest): Promise<NextResponse> {
  const token = req.nextUrl.searchParams.get("token");
  // MT-504: GoTrue forwards the deep-link as ``redirect_to`` (not
  // ``next``). The legacy code only read ``next``, so every email
  // click landed on ``/`` regardless of where the user came from.
  // Read both, prefer ``redirect_to``. ``linkType`` was dead code
  // (read but never used) and is dropped.
  const rawNext =
    req.nextUrl.searchParams.get("redirect_to")
    ?? req.nextUrl.searchParams.get("next");
  const next = rawNext ? (_resolveSafeNext(rawNext) ?? "/") : "/";

  if (!token) return redirectTo(req, "/login?error=link_expired");

  // Forward the form body (state field) + cookie header to FastAPI's
  // POST handler. FastAPI enforces the MT-66 double-submit check on
  // (form state, ``__hx_state`` cookie) and rejects 403 if either
  // half is missing or non-matching.
  const formBody = await req.text();
  const upstreamUrl = new URL(`${API_BASE}/auth/callback`);
  req.nextUrl.searchParams.forEach((v, k) => {
    upstreamUrl.searchParams.set(k, v);
  });

  let upstream: Response;
  try {
    upstream = await fetch(upstreamUrl.toString(), {
      method: "POST",
      cache: "no-store",
      redirect: "manual",
      headers: {
        "content-type":
          req.headers.get("content-type")
          ?? "application/x-www-form-urlencoded",
        cookie: req.headers.get("cookie") ?? "",
      },
      body: formBody,
    });
  } catch {
    return redirectTo(req, "/login?error=unknown");
  }

  // FastAPI signals success with 303 (See Other; canonical after a
  // POST→302 transition since RFC 7231) + Set-Cookie (the session
  // cookie). MT-700: we previously only accepted 302 here — the 18f15ac
  // refactor switched FastAPI to 303 (more correct per the spec) and
  // this proxy started classifying every successful login as failure
  // → "We couldn't finish that". Accept both, plus any 2xx for safety.
  const ok =
    upstream.status === 302
    || upstream.status === 303
    || (upstream.status >= 200 && upstream.status < 300);
  if (!ok) {
    if (upstream.status === 401) {
      return redirectTo(req, "/login?error=link_expired");
    }
    if (upstream.status === 403) {
      return redirectTo(req, "/login?error=invalid_state");
    }
    return redirectTo(req, "/login?error=unknown");
  }

  const cookies = getSetCookies(upstream.headers);
  const session = cookies.find((c) =>
    /^\s*(__Host-)?hireex-session=/i.test(c),
  );
  if (!session || !isHireexSessionValid(session)) {
    return redirectTo(req, "/login?error=cookie_invalid");
  }

  // Honour FastAPI's redirect target if it set one; otherwise use the
  // safe ``next`` from the original query. MT-504: FastAPI emits
  // ABSOLUTE URLs (``https://app.example.com/onboarding``) for the
  // ``Location`` header, so a strict ``SAFE_NEXT`` test on the raw
  // value would reject every legitimate redirect — extract the path
  // when the origin matches the deploy, otherwise fall back to the
  // sanitized ``next`` from the request query.
  const upstreamLocation = upstream.headers.get("location");
  const upstreamPath =
    upstreamLocation ? _resolveSafeNext(upstreamLocation) : null;
  const target = upstreamPath ?? next;

  const res = redirectTo(req, target);
  for (const c of cookies) res.headers.append("set-cookie", c);
  return res;
}
