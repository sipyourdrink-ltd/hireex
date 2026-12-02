/* Client form that POSTs `${API_BASE}/auth/login` with the user's
 * email. On success → /login?sent=1; on 429 → rate-limited copy.
 * MT-18: every visible string resolves through `useTranslations`.
 *
 * The error-key map is kept as URL-param keys → translation slugs so
 * the contract with the backend (which sends `?error=link_expired`
 * etc.) is preserved and the client just looks up the localized
 * message.
 *
 * Error surfacing posture: user-facing copy stays generic (security —
 * never leak backend internals), but every failure path logs a
 * structured `console.error` with status + body excerpt so an operator
 * with devtools open can diagnose 4xx/5xx/CORS without re-running the
 * flow. The same console line carries `[hireex/login]` so it's
 * grep-friendly across the noisy Next.js dev console.
 *
 * MT-909: debounce is now tier-split:
 *   • 1 s short debounce on error paths (unchanged quick-retry UX).
 *   • 60 s cooldown after a 202 success, matching the 5/h per-email
 *     budget cadence.  A visible countdown chip replaces the disabled-
 *     button silence.
 *   • Editing the email field clears any active lockout copy and
 *     resets the debounce (lockouts are per-email, not per-user). */
"use client";

import { useTranslations } from "next-intl";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState, useTransition } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { API_BASE } from "@/lib/api";

// Cloudflare Turnstile public site-key. The TEST key below is the
// always-passes dev key from
// developers.cloudflare.com/turnstile/troubleshooting/testing — it
// renders a visible "For testing only" banner to real visitors, so we
// only allow it through outside production. In production an unset
// NEXT_PUBLIC_TURNSTILE_SITE_KEY forces the form's render path into a
// degraded state (no widget mounted, submit blocked, visitor pointed at
// email). Build-arg flows: GitHub Actions docker.yml passes the value
// to web/Dockerfile via --build-args.
const TEST_TURNSTILE_SITE_KEY = "1x00000000000000000000AA";
const TURNSTILE_SITE_KEY =
  process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY ??
  (process.env.NODE_ENV === "production" ? "" : TEST_TURNSTILE_SITE_KEY);
const TURNSTILE_CONFIGURED = TURNSTILE_SITE_KEY.length > 0;
const TURNSTILE_SCRIPT_SRC =
  "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
// UX hedge: if the Turnstile bundle is being slow / blocked by an ad
// blocker, give it 5s to boot. After that we let the user submit
// without a token; the server-side precheck handles the missing-token
// path and fires a ``turnstile-fail`` event into Umami so the operator
// dashboard still surfaces the broken render.
const TURNSTILE_BOOT_TIMEOUT_MS = 5_000;
const TURNSTILE_PRECHECK_TIMEOUT_MS = 4_000;

declare global {
  interface Window {
    turnstile?: {
      render: (
        el: HTMLElement,
        params: {
          sitekey: string;
          callback?: (token: string) => void;
          "error-callback"?: (code?: string) => void;
          "expired-callback"?: () => void;
          action?: string;
          theme?: "auto" | "light" | "dark";
          size?: "normal" | "flexible" | "compact" | "invisible";
        },
      ) => string;
      reset: (widgetId?: string) => void;
      remove: (widgetId?: string) => void;
    };
  }
}

// MT-509: closed switch — refusing to render any unknown ?error
// value. Pre-fix the form mapped ``?error=<anything>`` straight into a
// localised string via ``t(errorKey)``; the i18n catalog returns plain
// strings today so the surface is XSS-safe, but a future translator
// who inserts HTML markup into ``app.json`` would re-introduce a
// reflected XSS. The closed set narrows the surface and makes the
// mapping easy to audit.
type KnownErrorKey = "link_expired" | "cookie_invalid" | "unknown";
const ERROR_TRANSLATION_KEYS: Record<KnownErrorKey, string> = {
  link_expired: "error_link_expired",
  cookie_invalid: "error_cookie_invalid",
  unknown: "error_unknown",
};

function _resolveErrorKey(raw: string | null): KnownErrorKey | null {
  if (!raw) return null;
  return raw === "link_expired" || raw === "cookie_invalid"
    ? raw
    : "unknown";
}

// MT-909: short debounce (error path) vs long cooldown (success path).
const DEBOUNCE_SHORT_MS = 1000;
const DEBOUNCE_SUCCESS_MS = 60_000; // 60 s — matches 5/h budget cadence

/** Truncate a response body for the dev-console log. Keeps the snippet
 *  short enough to read at a glance and avoids dumping multi-MB error
 *  pages that some upstream proxies emit on 502/504. */
function snippet(text: string, max = 240): string {
  return text.length <= max ? text : `${text.slice(0, max)}…`;
}

/** Format seconds as M:SS for the countdown chip. */
function formatCountdown(secs: number): string {
  const m = Math.floor(secs / 60);
  const s = secs % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

export function MagicLinkForm({
  error,
  next,
}: {
  error: string | null;
  next: string | null;
}) {
  const router = useRouter();
  const t = useTranslations("app.login");
  const [pending, startTransition] = useTransition();
  const [localError, setLocalError] = useState<string | null>(null);
  const [debounced, setDebounced] = useState(false);
  // MT-909: countdown state — seconds remaining in the 60 s success
  // cooldown, or 0 when idle.
  const [countdownSecs, setCountdownSecs] = useState(0);

  // Hold the debounce timer so unmount + the early-return path can both
  // clear it cleanly. The previous version called window.setTimeout on
  // every submit and relied on the function expiring; on a fast double
  // tap that orphaned a timer that could fire after navigation, briefly
  // re-enabling a button on a stale render.
  const debounceTimer = useRef<number | null>(null);
  // MT-909: interval handle for the 1-s countdown tick.
  const countdownInterval = useRef<number | null>(null);
  // Track the email that triggered the last successful send so we can
  // detect when the user has switched to a different address.
  const lastSentEmail = useRef<string | null>(null);

  // MT-AUTH-4 / 2026-05-07: Turnstile widget refs + token state. The
  // widget is rendered into ``turnstileRef`` once the bundle has
  // booted; ``tsToken`` carries the most recent challenge token (or
  // ``null`` if the user hasn't solved it yet / the token expired).
  const turnstileRef = useRef<HTMLDivElement | null>(null);
  const widgetIdRef = useRef<string | null>(null);
  const [tsToken, setTsToken] = useState<string | null>(null);

  const fallback = t("error_unknown");
  // MT-509: resolve via the closed switch — any unknown ?error value
  // collapses to the generic ``error_unknown`` instead of being
  // reflected verbatim into the DOM.
  const knownErrorKey = _resolveErrorKey(error);
  const errorKey = knownErrorKey
    ? ERROR_TRANSLATION_KEYS[knownErrorKey]
    : null;
  const message =
    localError ??
    (errorKey ? t(errorKey as Parameters<typeof t>[0]) ?? fallback : null);

  /** Clear the countdown interval and reset the countdown state. */
  function clearCountdown(): void {
    if (countdownInterval.current != null) {
      window.clearInterval(countdownInterval.current);
      countdownInterval.current = null;
    }
    setCountdownSecs(0);
  }

  // Belt-and-braces cleanup: the parent route swap (router.replace on
  // success) unmounts the form, but unhandled timers keep React's dev
  // overlay angry. Cleaning the ref drops that warning.
  useEffect(() => {
    return () => {
      if (debounceTimer.current != null) {
        window.clearTimeout(debounceTimer.current);
        debounceTimer.current = null;
      }
      if (countdownInterval.current != null) {
        window.clearInterval(countdownInterval.current);
        countdownInterval.current = null;
      }
    };
  }, []);

  // MT-AUTH-4 / 2026-05-07: lazy-load the Turnstile JS bundle and mount
  // the widget against ``turnstileRef`` in explicit-rendering mode.
  // Boot times out after TURNSTILE_BOOT_TIMEOUT_MS; we surrender to a
  // null-token submit rather than block the user — the server-side
  // precheck still fires a ``turnstile-fail`` event so the operator
  // dashboard sees the broken render.
  useEffect(() => {
    if (typeof window === "undefined") return;
    // Production with no NEXT_PUBLIC_TURNSTILE_SITE_KEY: don't load the
    // widget at all. The render path swaps in a degraded panel so the
    // visitor sees a real message rather than the test-key warning.
    if (!TURNSTILE_CONFIGURED) return;
    const existing = document.querySelector<HTMLScriptElement>(
      `script[src^="${TURNSTILE_SCRIPT_SRC.split("?")[0]}"]`,
    );
    if (!existing) {
      const s = document.createElement("script");
      s.src = TURNSTILE_SCRIPT_SRC;
      s.async = true;
      s.defer = true;
      document.head.appendChild(s);
    }
    let cancelled = false;
    const start = Date.now();
    const tick = (): void => {
      if (cancelled) return;
      if (window.turnstile && turnstileRef.current && !widgetIdRef.current) {
        widgetIdRef.current = window.turnstile.render(turnstileRef.current, {
          sitekey: TURNSTILE_SITE_KEY,
          action: "magic-link",
          theme: "auto",
          size: "flexible",
          // Argument is the Turnstile token — renamed from ``t`` to
          // avoid shadowing the next-intl translator in the outer
          // closure scope.
          callback: (token) => setTsToken(token),
          "error-callback": () => setTsToken(null),
          "expired-callback": () => setTsToken(null),
        });
        return;
      }
      if (Date.now() - start > TURNSTILE_BOOT_TIMEOUT_MS) {
        // Surrender — let the form submit without a token.
        return;
      }
      window.setTimeout(tick, 120);
    };
    tick();
    return () => {
      cancelled = true;
      if (widgetIdRef.current && window.turnstile) {
        try {
          window.turnstile.remove(widgetIdRef.current);
        } catch {
          /* noop */
        }
      }
      widgetIdRef.current = null;
    };
  }, []);

  /** Reset the Turnstile widget so the next submit gets a fresh token. */
  const resetTurnstile = useCallback((): void => {
    setTsToken(null);
    if (widgetIdRef.current && window.turnstile) {
      try {
        window.turnstile.reset(widgetIdRef.current);
      } catch {
        /* noop */
      }
    }
  }, []);

  /** Run the server-side Turnstile precheck — never throws. Returns the
   *  precheck verdict but the form proceeds either way today
   *  (defense-in-depth via /auth/login's per-email + per-IP limiters).
   *  The Umami event is fired by the server route as a side-effect. */
  async function runTurnstilePrecheck(): Promise<{ pass: boolean }> {
    try {
      const res = await fetch("/api/turnstile-precheck", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ "cf-turnstile-response": tsToken ?? "" }),
        cache: "no-store",
        signal: AbortSignal.timeout(TURNSTILE_PRECHECK_TIMEOUT_MS),
      });
      if (!res.ok) return { pass: false };
      const j = (await res.json().catch(() => ({}))) as {
        pass?: boolean;
      };
      return { pass: Boolean(j.pass) };
    } catch {
      // Network-level / timeout — don't gate the user; let /auth/login
      // run with the existing limiters as the only line of defense.
      return { pass: false };
    }
  }

  /** Arm the submit debounce.
   *
   * @param durationMs  1 s for error paths; 60 s for the success path
   *                    (MT-909).
   * @param withCountdown  When true, also start the visible 1-s tick.
   */
  function armDebounce(durationMs: number, withCountdown = false): void {
    setDebounced(true);
    if (debounceTimer.current != null) {
      window.clearTimeout(debounceTimer.current);
    }
    debounceTimer.current = window.setTimeout(() => {
      setDebounced(false);
      debounceTimer.current = null;
      clearCountdown();
    }, durationMs);

    if (withCountdown) {
      clearCountdown();
      const totalSecs = Math.round(durationMs / 1000);
      setCountdownSecs(totalSecs);
      countdownInterval.current = window.setInterval(() => {
        setCountdownSecs((prev) => {
          if (prev <= 1) {
            // The debounceTimer will fire shortly; just stop ticking.
            if (countdownInterval.current != null) {
              window.clearInterval(countdownInterval.current);
              countdownInterval.current = null;
            }
            return 0;
          }
          return prev - 1;
        });
      }, 1000);
    }
  }

  /** MT-909: called from the email input's onChange.
   *  If the user edits the address after a rate-limit error (or any
   *  local error), reset the debounce and clear the copy — the lockout
   *  is per-email, not per-user. */
  function onEmailChange(e: React.ChangeEvent<HTMLInputElement>): void {
    const newEmail = e.currentTarget.value.trim();
    if (newEmail !== lastSentEmail.current && lastSentEmail.current !== null) {
      // User is typing a different address — clear all lockout state.
      setLocalError(null);
      setDebounced(false);
      clearCountdown();
      if (debounceTimer.current != null) {
        window.clearTimeout(debounceTimer.current);
        debounceTimer.current = null;
      }
    }
  }

  function onSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending || debounced) return;
    setLocalError(null);

    const data = new FormData(event.currentTarget);
    const email = String(data.get("email") ?? "").trim();
    if (!email) {
      // Validation precedes the debounce arm so an empty-email submit
      // doesn't lock the button for 1 s with no spinner.
      setLocalError(t("error_missing_email"));
      return;
    }

    startTransition(async () => {
      try {
        // MT-AUTH-4 / 2026-05-07: Turnstile precheck. Fire-and-await so
        // the Umami pass/fail event lands BEFORE the auth call (one
        // dashboard row per attempt). The verdict is informational
        // today — we don't block on a fail because corp-firewall users
        // legitimately fail the JS challenge and should still get the
        // magic link. The auth API's per-email and per-IP limiters
        // remain the abuse gate of record.
        await runTurnstilePrecheck();

        const res = await fetch(`${API_BASE}/auth/login`, {
          method: "POST",
          headers: { "content-type": "application/json" },
          credentials: "include",
          cache: "no-store",
          body: JSON.stringify({ email, next }),
        });
        if (res.ok) {
          // MT-909: 60 s success cooldown with visible countdown chip.
          lastSentEmail.current = email;
          armDebounce(DEBOUNCE_SUCCESS_MS, true);
          // Umami goal — fire only on a real 2xx, not on click. Guard
          // for SSR / blocked tracker so the success path never throws
          // when an ad-blocker eats the loader.
          if (
            typeof window !== "undefined" &&
            (window as unknown as { umami?: { track: (n: string) => void } }).umami
          ) {
            (window as unknown as { umami: { track: (n: string) => void } }).umami.track(
              "app-magic-link-sent",
            );
          }
          // Preserve `next` across the success redirect so a /login?sent=1
          // refresh keeps the post-auth target the user originally asked
          // for. Without this, an operator who hits "Send link" then
          // refreshes loses the redirect chain.
          const successUrl = next
            ? `/login?sent=1&next=${encodeURIComponent(next)}`
            : "/login?sent=1";
          // Drop the stale Turnstile token so a back-button + retry
          // gets a fresh challenge.
          resetTurnstile();
          router.replace(successUrl);
          return;
        }
        // Any non-2xx path — reset Turnstile so the user's retry isn't
        // gated on a stale / consumed token.
        resetTurnstile();
        // Surface the failure to the dev console with status + body
        // excerpt — operators get an actionable signal without leaking
        // backend internals into the visible UI.
        const bodyText = await res.text().catch(() => "");
        console.error(
          `[hireex/login] POST ${API_BASE}/auth/login → ${res.status}`,
          { status: res.status, body: snippet(bodyText) },
        );
        // P1-auth: render copy keyed on the backend's documented status
        // contract. The body shape is always {detail, ...}; for 429 we
        // also pull retry_after_s for the countdown wording.
        let parsed: { detail?: string; retry_after_s?: number } = {};
        try {
          parsed = JSON.parse(bodyText) as typeof parsed;
        } catch {
          parsed = {};
        }
        if (res.status === 422) {
          // EmailStr validation rejection — render the friendly copy
          // inline in the magic-link card. Backend sentence already
          // matches; prefer the localised translation key when present
          // so non-English visitors see the right phrasing.
          setLocalError(t("error_invalid_email") ?? parsed.detail ?? fallback);
          // MT-909: short debounce only — let the user correct the typo.
          armDebounce(DEBOUNCE_SHORT_MS);
          return;
        }
        if (res.status === 429) {
          // Per-email rate limit (5/h) or per-IP cap. The body carries
          // ``retry_after_s`` so the countdown reads precisely; fall
          // back to the no-context phrasing for legacy responses that
          // forgot the field.
          const retry = parsed.retry_after_s ?? 0;
          if (retry > 0) {
            const minutes = Math.max(1, Math.ceil(retry / 60));
            setLocalError(
              t("error_rate_limited_minutes", { minutes }) ??
                t("error_rate_limited"),
            );
          } else {
            setLocalError(t("error_rate_limited"));
          }
          // MT-909: short debounce for 429 too — the lockout copy is
          // already shown; allow the user to switch email immediately.
          armDebounce(DEBOUNCE_SHORT_MS);
          return;
        }
        if (res.status === 502) {
          setLocalError(t("error_gotrue_down") ?? parsed.detail ?? fallback);
          armDebounce(DEBOUNCE_SHORT_MS);
          return;
        }
        if (res.status === 503) {
          setLocalError(t("error_db_down") ?? parsed.detail ?? fallback);
          armDebounce(DEBOUNCE_SHORT_MS);
          return;
        }
        setLocalError(t("error_unknown"));
        armDebounce(DEBOUNCE_SHORT_MS);
      } catch (err) {
        // Network-level failure (CORS, DNS, offline). Keep the user-
        // facing copy generic; print the underlying error to the
        // console for debug.
        console.error(
          `[hireex/login] POST ${API_BASE}/auth/login threw`,
          err,
        );
        resetTurnstile();
        setLocalError(t("error_unknown"));
        armDebounce(DEBOUNCE_SHORT_MS);
      }
    });
  }

  const isCountingDown = countdownSecs > 0;

  return (
    <form onSubmit={onSubmit} className="flex flex-col gap-3 px-6 pb-2">
      {message ? (
        <div
          role="alert"
          className="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-sm text-destructive"
        >
          {message}
        </div>
      ) : null}
      {!TURNSTILE_CONFIGURED ? (
        <div
          role="status"
          aria-live="polite"
          className="rounded-md border border-foreground/15 bg-background/60 px-4 py-3 text-sm leading-snug"
        >
          Sign-in is briefly unavailable. Email{" "}
          <a
            href="mailto:alex@hireex.ai"
            className="font-medium underline"
          >
            alex@hireex.ai
          </a>{" "}
          and I&apos;ll send you a link by hand.
        </div>
      ) : null}
      <Input
        name="email"
        type="email"
        autoComplete="email"
        inputMode="email"
        autoFocus
        required
        placeholder={t("email_placeholder")}
        aria-label={t("email_aria")}
        onChange={onEmailChange}
        disabled={!TURNSTILE_CONFIGURED}
      />
      {/* Cloudflare Turnstile widget mounts here when configured.
          ``min-h-[68px]`` reserves space to prevent layout shift between
          pre-boot and post-render. ``aria-hidden`` suppresses the empty
          container in the AT tree pre-boot. */}
      {TURNSTILE_CONFIGURED ? (
        <div
          ref={turnstileRef}
          aria-hidden={tsToken == null}
          className="min-h-[68px]"
        />
      ) : null}
      <Button
        type="submit"
        size="touch"
        disabled={pending || debounced || !TURNSTILE_CONFIGURED}
      >
        {pending
          ? t("submit_pending")
          : isCountingDown
            ? t("resend_countdown", { time: formatCountdown(countdownSecs) })
            : t("submit_idle")}
      </Button>
    </form>
  );
}
