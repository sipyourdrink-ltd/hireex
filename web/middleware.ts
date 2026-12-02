/* Edge middleware: auth gate (MT-05) + locale detection (MT-18).
 *
 * MT-331: the MT-10 legacy /ingest|/score|/agent → /advanced/* bounce
 * was deleted; those paths are first-class Nerd-Pack-gated routes now
 * and the redirect was actively breaking the post-MT-51 subscriber
 * flow.
 *
 * MT-18 layers next-intl's locale-prefix routing on top of the
 * remaining pipeline:
 *
 *   1. Strip the locale segment (if any) so the auth check below
 *      operates on the path the original middleware understood.
 *   2. Allowlist (login, callback, healthz, _next, …) → hand off to
 *      the next-intl middleware so the `Accept-Language` →
 *      `hireex-locale` cookie → default-locale chain runs and sets
 *      the cookie for subsequent visits.
 *   3. Auth check stays on the resolved (locale-stripped) path; on
 *      success the next-intl middleware still wraps the response so
 *      the locale cookie keeps tracking the user's choice.
 *
 * Cookie-deletion policy (MT-69):
 * The previous implementation deleted the session cookie on EVERY
 * non-2xx from the upstream `/auth/session` probe — including the
 * fetch-throws catch branch and any 5xx. A single transient blip
 * (CF Edge cold-start, rate-limit, container restart, brief DB lock)
 * therefore wiped a freshly-minted cookie, bounced the user to /login,
 * and any retry walked back into the same loop until the upstream
 * recovered. The current policy only deletes when the upstream is
 * *definitively* sure the token is bad — a 401/403 with the
 * `x-auth-result: invalid` marker the FastAPI `get_current_user` dep
 * now stamps on every kill-switch raise. Plain 401 (no marker) is
 * treated as a transient probe failure: redirect to /login but keep
 * the cookie so the next request can re-validate. Stale cookies are
 * still cleaned up by the JWT `exp` claim (the browser auto-evicts
 * them via Max-Age) and by /auth/logout.
 *
 * The cookie is expired with the Domain attribute taken from
 * ``HIREEX_COOKIE_DOMAIN`` (e.g. ``.example.com`` when the app and API
 * share a parent domain). When that variable is unset the Domain attr
 * is dropped so the browser scopes the deletion to the current host.
 */

import type { NextRequest } from "next/server";
import { NextResponse } from "next/server";
import createIntlMiddleware from "next-intl/middleware";

import { LOCALES } from "@/i18n/config";
import { routing } from "@/i18n/routing";

/**
 * MT-180: build a per-request nonce + CSP that does NOT include
 * `'unsafe-inline'`. We attach the nonce to the request via
 * `x-hireex-csp-nonce` so the root layout can read it through
 * `headers()` and stamp it onto every developer-authored inline
 * `<script>`; the production CSP is set on the response so it
 * overrides the looser policy Caddy applies at the edge.
 */
function buildCspNonce(): string {
  // 16 bytes → 22-char URL-safe base64; satisfies CSP nonce length
  // recommendations (>= 128 bits of entropy) without dragging in `crypto`.
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return btoa(String.fromCharCode(...bytes))
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/g, "");
}

/** API base used for the upstream session probe. Falls back to the
 *  local dev default (same value as ``.env.local.example``); deployments
 *  set ``NEXT_PUBLIC_API_BASE`` explicitly. */
const DEFAULT_API_BASE = "http://127.0.0.1:8000";

function resolveApiBase(): string {
  return process.env.NEXT_PUBLIC_API_BASE || DEFAULT_API_BASE;
}

/** Origin (scheme + host + port) of the configured API base, or ``null``
 *  when the value is not an absolute URL (e.g. a same-origin path). */
function resolveApiOrigin(): string | null {
  try {
    return new URL(resolveApiBase()).origin;
  } catch {
    return null;
  }
}

/** Optional Domain attribute for the session cookie, e.g. ``.example.com``
 *  when the app and API live on sibling subdomains. Unset → host-only. */
function resolveCookieDomain(): string | undefined {
  const raw = process.env.HIREEX_COOKIE_DOMAIN?.trim();
  return raw ? raw : undefined;
}

function buildCsp(nonce: string): string {
  // `strict-dynamic` lets the nonce-tagged scripts pull in trusted
  // children (Next runtime chunks) without us listing every hash.
  // No `'unsafe-inline'` — that was the entire point of the policy.
  //
  // ``connect-src`` allows the configured API origin (derived from
  // ``NEXT_PUBLIC_API_BASE``) so browser fetches to the API are not
  // blocked; no other third-party origin is allowed.
  //
  // 2026-08-15: ``challenges.cloudflare.com`` is gone from script-src,
  // connect-src and frame-src. The Turnstile bundle was mounted by
  // exactly one component — the magic-link form on /login — which was
  // deleted when HireEx closed, along with its /api/turnstile-precheck
  // companion. A third-party origin allowed for a widget nothing
  // mounts is pure attack surface, so the policy shrinks with the
  // feature. ``frame-src`` had no other entry and is now 'none'.
  // (MT-AUTH-4 / 2026-05-07 added them: the api.js bootstrap is loaded
  // unhashed, so 'strict-dynamic' alone did not cover the children it
  // spawned and an explicit allow-list was needed. That reasoning
  // stands if Turnstile ever comes back.)
  //
  // If a reverse proxy in front of the app also sets a CSP, it must
  // mirror these entries.
  const apiOrigin = resolveApiOrigin();
  const connectSrc = apiOrigin ? `connect-src 'self' ${apiOrigin}` : "connect-src 'self'";
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'`,
    "style-src 'self' 'unsafe-inline'",
    connectSrc,
    "img-src 'self' data: https:",
    "font-src 'self' data:",
    "frame-src 'none'",
    "frame-ancestors 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "object-src 'none'",
    "upgrade-insecure-requests",
  ].join("; ");
}

function attachCsp(req: NextRequest, res: NextResponse): NextResponse {
  const nonce = buildCspNonce();
  res.headers.set("Content-Security-Policy", buildCsp(nonce));
  // Echo the nonce on a request-scoped header so server components can
  // pick it up via `next/headers`'s `headers()`.
  res.headers.set("x-hireex-csp-nonce", nonce);
  // Keep request-side too for cases where downstream middleware reads it.
  req.headers.set("x-hireex-csp-nonce", nonce);
  return res;
}

// next-intl middleware: handles `/` → `/<detected-locale>` redirects,
// strips the locale prefix for downstream handlers, and stamps the
// `hireex-locale` cookie based on `Accept-Language`.
const intlMiddleware = createIntlMiddleware(routing);

/* MT-202: edge-side HS256 JWT verification.
 *
 * GoTrue signs ``hireex-session`` cookies with HS256 against the same
 * secret the backend reads as ``HIREEX_AUTH__JWT_SECRET``. We mirror
 * it to the edge as ``JWT_SHARED_SECRET`` (server-only env, never
 * shipped to the browser). The verifier uses Web Crypto's HMAC-SHA256
 * primitive — present in the Vercel / Cloudflare / Node 20 edge
 * runtimes — so we don't pull in ``jose`` or any other npm dep.
 *
 * Failure modes:
 *   - "no_secret": JWT_SHARED_SECRET is unset → fall back to the
 *     upstream probe so dev / preview deploys without the secret keep
 *     working.
 *   - "malformed": cookie is not a valid 3-part JWT or claims are
 *     unparseable → fall back to the upstream probe (which also stamps
 *     the ``x-auth-result: invalid`` marker for definitive bad tokens).
 *   - "expired": ``exp`` claim is in the past → clear the cookie and
 *     bounce to /login. Browser ``Max-Age`` should evict the cookie on
 *     its own, but a stale tab can still send an expired token.
 *   - "ok": signature valid + unexpired → trust for the request.
 *
 * The backend ``get_current_user`` dep continues to do the
 * authoritative DB revocation check on every request, so a session
 * revoked via /admin/users/{uid}/revoke-sessions still 401s within
 * one request cycle. We only skip the *middleware* probe.
 */
type JwtVerifyResult =
  | { kind: "ok"; userId: string; isAdmin: boolean }
  | { kind: "expired" }
  | { kind: "no_secret" }
  | { kind: "malformed" };

interface JwtClaims {
  sub?: string;
  exp?: number;
  is_admin?: boolean;
  is_ultra_admin?: boolean;
  // GoTrue stamps app-specific claims under app_metadata.
  app_metadata?: { is_admin?: boolean; is_ultra_admin?: boolean };
}

// MT-500: edge JWT clock-skew tolerance must match the backend's
// ``cfg.jwt_leeway_seconds`` (default 60s, configurable via
// ``HIREEX_AUTH__JWT_LEEWAY_SECONDS`` on the API and ``JWT_LEEWAY_SECONDS``
// on the edge). Pre-fix the edge tolerance was hard-coded to 10s, so a
// drifting host clock evicted the session ~50s before the backend would
// have accepted the same JWT. Floor at 5s to keep the gate sane and ceil
// at 600s so a misconfigured deploy can't keep an expired JWT alive for
// hours.
function _resolveJwtLeewaySeconds(): number {
  const raw = Number(process.env.JWT_LEEWAY_SECONDS ?? "60");
  if (!Number.isFinite(raw)) return 60;
  return Math.min(600, Math.max(5, Math.floor(raw)));
}
const JWT_LEEWAY_SECONDS = _resolveJwtLeewaySeconds();

let _hmacKey: Promise<CryptoKey> | null = null;

function loadHmacKey(secret: string): Promise<CryptoKey> {
  if (_hmacKey) return _hmacKey;
  const enc = new TextEncoder();
  _hmacKey = crypto.subtle.importKey(
    "raw",
    enc.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["verify"],
  );
  return _hmacKey;
}

function base64UrlDecode(part: string): Uint8Array {
  // Re-pad and convert URL-safe alphabet → standard base64.
  const pad = part.length % 4 === 0 ? "" : "=".repeat(4 - (part.length % 4));
  const b64 = (part + pad).replace(/-/g, "+").replace(/_/g, "/");
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i);
  return out;
}

async function verifyEdgeJwt(token: string): Promise<JwtVerifyResult> {
  const secret = process.env.JWT_SHARED_SECRET;
  if (!secret) return { kind: "no_secret" };

  const parts = token.split(".");
  if (parts.length !== 3) return { kind: "malformed" };

  let claims: JwtClaims;
  try {
    const headerBytes = base64UrlDecode(parts[0]);
    const payloadBytes = base64UrlDecode(parts[1]);
    const header = JSON.parse(new TextDecoder().decode(headerBytes)) as {
      alg?: string;
    };
    if (header.alg !== "HS256") return { kind: "malformed" };
    claims = JSON.parse(new TextDecoder().decode(payloadBytes)) as JwtClaims;
  } catch {
    return { kind: "malformed" };
  }

  let valid = false;
  try {
    const key = await loadHmacKey(secret);
    // ``crypto.subtle`` requires an ``ArrayBuffer`` (NOT
    // ``SharedArrayBuffer``); copy into a fresh, owned buffer to
    // narrow the TypeScript type unambiguously.
    const sigBytes = base64UrlDecode(parts[2]);
    const sig = new ArrayBuffer(sigBytes.byteLength);
    new Uint8Array(sig).set(sigBytes);
    const dataBytes = new TextEncoder().encode(`${parts[0]}.${parts[1]}`);
    const data = new ArrayBuffer(dataBytes.byteLength);
    new Uint8Array(data).set(dataBytes);
    valid = await crypto.subtle.verify("HMAC", key, sig, data);
  } catch {
    return { kind: "malformed" };
  }
  if (!valid) return { kind: "malformed" };

  // ``exp`` is seconds-since-epoch per RFC 7519. Edge tolerance MUST be
  // >= backend ``cfg.jwt_leeway_seconds`` (default 60s; configured via
  // ``JWT_LEEWAY_SECONDS`` env var) — otherwise the edge logs the user
  // out ~50s before the backend would accept the same JWT, drops the
  // session cookie, and forces another magic-link round trip
  // (MT-500). The env var is read at module load and clamped to a
  // sensible floor.
  const nowSec = Math.floor(Date.now() / 1000);
  if (typeof claims.exp === "number" && claims.exp + JWT_LEEWAY_SECONDS < nowSec) {
    return { kind: "expired" };
  }

  const userId = typeof claims.sub === "string" ? claims.sub : "";
  if (!userId) return { kind: "malformed" };
  const meta = claims.app_metadata ?? {};
  const isAdmin = Boolean(
    claims.is_admin || claims.is_ultra_admin || meta.is_admin || meta.is_ultra_admin,
  );
  return { kind: "ok", userId, isAdmin };
}

const ALLOW = [
  /^\/login$/,
  /^\/auth\/callback$/,
  /^\/api\/auth\/me$/,
  /^\/api\/auth\/logout$/,
  // MT-344: /pricing is the public marketing-grade plan comparison page;
  // anonymous visitors must be able to read it without bouncing to /login.
  // The CTAs themselves are gated client-side and route through /login when
  // there is no session cookie on file.
  /^\/pricing$/,
  /^\/_next\//,
  /^\/favicon\.ico$/,
  /^\/healthz$/,
];

const SESSION_COOKIE = "hireex-session";
// P1-cookie: prefixed cookie name on host-only deploys (no Domain set).
// The browser refuses to set a __Host- cookie with a Domain attribute,
// so this only appears when the API runs without HIREEX_AUTH__COOKIE_DOMAIN.
// The full deploy matrix lives in `core/config.AuthSettings.cookie_attrs`;
// the edge has to read both names because a redeploy can flip the
// resolved name between requests during a host-only ↔ domain-scoped
// rotation.
const HOST_SESSION_COOKIE = "__Host-hireex-session";

/**
 * Returns the live session cookie value, preferring the __Host- prefix
 * (host-only deploy) and falling back to the legacy bare name. If both
 * are present (mid-rotation between domain-scoped and host-only) the
 * prefixed one wins because the prefix is only ever set with Secure +
 * no Domain, so it carries the strongest browser invariants.
 */
function readSessionCookie(req: NextRequest): string | undefined {
  return (
    req.cookies.get(HOST_SESSION_COOKIE)?.value ??
    req.cookies.get(SESSION_COOKIE)?.value
  );
}

// MT-331: the MT-10 LEGACY_REDIRECTS that bounced /ingest|/score|/agent
// (and /agent/<sub>) to /advanced/* were removed. MT-51 reintroduced
// those paths as Nerd-Pack-gated routes, so the redirect was rewriting
// every paying subscriber's sidebar click into a /advanced/* URL that
// fails the localStorage gate at the Advanced layout and lands them
// back on /. The /advanced/* surface is gated separately (see MT-330);
// these four paths are now first-class app routes with their own
// NerdPackGate at the layout layer. The legacy `Deprecation` / `Sunset`
// headers stamped on every redirected request are gone with the block.

/** Locale prefix matcher: `^/(ru|es|pl|he)(/|$)` — `en` is prefix-free
 *  (`as-needed`) so it stays implicit. */
const LOCALE_PREFIX_RE = new RegExp(
  `^/(${LOCALES.filter((l) => l !== routing.defaultLocale).join("|")})(/|$)`,
);

function stripLocale(pathname: string): { stripped: string; prefix: string } {
  const match = pathname.match(LOCALE_PREFIX_RE);
  if (!match) return { stripped: pathname, prefix: "" };
  const prefix = `/${match[1]}`;
  const rest = pathname.slice(prefix.length) || "/";
  return { stripped: rest, prefix };
}

function isAllowed(pathname: string): boolean {
  return ALLOW.some((re) => re.test(pathname));
}

function buildLoginRedirect(
  req: NextRequest,
  clear: boolean,
  prefix: string,
): NextResponse {
  const url = req.nextUrl.clone();
  const target = req.nextUrl.pathname + req.nextUrl.search;
  url.pathname = `${prefix}/login`;
  url.search = `?next=${encodeURIComponent(target)}`;
  const res = NextResponse.redirect(url, { status: 302 });
  if (clear) {
    // MT-188: clear both names so a rolling rename does not leave a
    // zombie cookie. The __Host- cookie cannot carry a Domain attr
    // (the browser would reject it), so target it host-only.
    res.cookies.delete({
      name: SESSION_COOKIE,
      path: "/",
      domain: resolveCookieDomain(),
    });
    res.cookies.delete({ name: HOST_SESSION_COOKIE, path: "/" });
  }
  return res;
}

/** Identity resolved by the middleware. `redirect` is set when the upstream
 *  fallback decides we must bounce to /login (transient probe failure,
 *  401/403, etc.); the caller forwards it untouched. */
type SessionResolution =
  | { kind: "identity"; userId: string | null; isAdmin: boolean }
  | { kind: "redirect"; res: NextResponse };

/** Probe the FastAPI ``/auth/session`` endpoint for revocation + identity.
 *
 * Used as a fallback when the local edge JWT verify is inconclusive
 * (``no_secret`` / ``malformed``) so dev / preview deploys without
 * ``JWT_SHARED_SECRET`` keep working and revoked sessions still 401 within
 * one request cycle. */
async function resolveViaUpstreamProbe(
  req: NextRequest,
  prefix: string,
): Promise<SessionResolution> {
  const apiBase = resolveApiBase();
  let meRes: Response;
  try {
    meRes = await fetch(`${apiBase}/auth/session`, {
      method: "GET",
      headers: { cookie: req.headers.get("cookie") ?? "" },
      cache: "no-store",
    });
  } catch {
    return { kind: "redirect", res: buildLoginRedirect(req, false, prefix) };
  }

  if (meRes.status === 401 || meRes.status === 403) {
    const definitive = meRes.headers.get("x-auth-result") === "invalid";
    return {
      kind: "redirect",
      res: buildLoginRedirect(req, definitive, prefix),
    };
  }
  if (!meRes.ok) {
    return { kind: "redirect", res: buildLoginRedirect(req, false, prefix) };
  }

  try {
    const body = (await meRes.json()) as {
      user_id?: string;
      is_admin?: boolean;
      is_ultra_admin?: boolean;
    };
    const userId = typeof body.user_id === "string" ? body.user_id : null;
    return {
      kind: "identity",
      userId,
      isAdmin: Boolean(body.is_admin || body.is_ultra_admin),
    };
  } catch {
    return { kind: "identity", userId: null, isAdmin: false };
  }
}

/** Apply the local JWT verify; on `expired` returns a /login bounce that
 *  also clears the cookie, on `no_secret`/`malformed` falls back to the
 *  upstream probe. */
async function resolveSession(
  req: NextRequest,
  cookieVal: string,
  prefix: string,
): Promise<SessionResolution> {
  const verifyResult = await verifyEdgeJwt(cookieVal);
  if (verifyResult.kind === "ok") {
    return {
      kind: "identity",
      userId: verifyResult.userId,
      isAdmin: verifyResult.isAdmin,
    };
  }
  if (verifyResult.kind === "expired") {
    // Hard-expired token — clear the cookie and bounce to /login so the
    // next request does not re-attempt the dead JWT.
    return { kind: "redirect", res: buildLoginRedirect(req, true, prefix) };
  }
  // ``no_secret`` / ``malformed`` → fall back so revoked sessions still
  // 401 and dev hosts without JWT_SHARED_SECRET keep working.
  return resolveViaUpstreamProbe(req, prefix);
}

export async function middleware(req: NextRequest): Promise<NextResponse> {
  const { pathname } = req.nextUrl;
  const { stripped, prefix } = stripLocale(pathname);

  // MT-371: ``/auth/callback`` MUST NOT trip next-intl's locale-prefix
  // redirect. With ``localePrefix:'as-needed'`` a returning visitor whose
  // ``hireex-locale`` cookie is non-default would otherwise get a 30x from
  // ``/auth/callback?token=...`` → ``/<locale>/auth/callback?token=...`` —
  // an extra hop on top of the GoTrue → Caddy → Next.js → FastAPI chain.
  // Short-circuit straight past intlMiddleware so the route handler runs
  // at the raw path.
  if (stripped === "/auth/callback") {
    return attachCsp(req, NextResponse.next());
  }

  if (isAllowed(stripped)) return attachCsp(req, intlMiddleware(req));

  const cookieVal = readSessionCookie(req);
  if (!cookieVal) {
    return attachCsp(req, buildLoginRedirect(req, false, prefix));
  }

  // MT-202: verify the GoTrue HS256 JWT locally on the edge; falls back to
  // the upstream ``/auth/session`` probe on missing-secret / malformed so
  // dev / preview deploys keep working. The backend dep does the
  // authoritative DB revocation check on every request — we only skip the
  // *middleware* probe.
  const session = await resolveSession(req, cookieVal, prefix);
  if (session.kind === "redirect") return attachCsp(req, session.res);

  const { userId, isAdmin } = session;

  // MT-336: defence-in-depth — non-admin users hitting `/admin/*` get
  // bounced to `/` so the admin shell never paints (even on a
  // first-paint race with `useCurrentUser`). The per-page API gate
  // already 403s the data; this hides the existence of the surface.
  if (stripped.startsWith("/admin") && !isAdmin) {
    const url = req.nextUrl.clone();
    url.pathname = prefix || "/";
    url.search = "";
    return attachCsp(req, NextResponse.redirect(url, { status: 302 }));
  }

  // Hand off to next-intl so it can attach the locale cookie + rewrite
  // the request. We then layer the user-id header + CSP nonce on top.
  const res = intlMiddleware(req);
  if (userId) res.headers.set("x-hireex-user-id", userId);
  return attachCsp(req, res);
}

export const config = {
  matcher: [
    // Skip Next internals AND `/api/*` API route handlers AND static
    // assets. The `/api/*` exclusion is important because next-intl's
    // wrapped middleware would otherwise add locale-prefix alternates
    // and rewrite requests, which causes /api/auth/me to 404 even
    // though the route handler exists in the build (verified live
    // 2026-04-25 — without this exclusion the middleware's auth
    // probe to /api/auth/me returned 404 from next-intl's locale
    // dispatcher, the cookie was deleted, and every authenticated
    // request bounced to /login).
    // ``email-templates/`` excluded so GoTrue can fetch raw HTML from
    // ``http://web:3000/email-templates/*.html`` without next-intl
    // redirecting it to ``/<locale>/login`` (root cause of the
    // "magic-link email body shows the login page" regression on
    // 2026-04-26 — the auth middleware ran on the static HTML path
    // and bounced unauthenticated requests to the login page, which
    // is what landed in users' inboxes).
    "/((?!_next/static|_next/image|api/|favicon.ico|email-templates/|.*\\.(?:png|jpg|jpeg|gif|svg|webp|ico|css|js|map|txt|woff|woff2|ttf|html)).*)",
  ],
};
