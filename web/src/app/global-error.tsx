/* MT-610 — root-level error boundary.
 *
 * Next 16 requires `global-error.tsx` to render its own `<html>` shell
 * because it replaces the root layout when the error is thrown above
 * the locale segment (e.g. metadata generation, root middleware).
 * Locale-aware copy lives in `[locale]/error.tsx`; this boundary is the
 * last-ditch fallback when even the locale layout couldn't paint.
 *
 * The component stays minimal: no next-intl client, no design tokens
 * beyond inline styles — anything more couples us to a state the
 * caller may have already lost. The `reset()` callback retries the
 * route segment without a full reload, matching Next 16 conventions.
 */
"use client";

import { useEffect } from "react";

interface GlobalErrorProps {
  error: Error & { digest?: string };
  reset: () => void;
}

export default function GlobalError({ error, reset }: GlobalErrorProps) {
  useEffect(() => {
    // Bare `console.error` is the agreed audit hook for this layer
    // until a Sentry client is wired (MT-348 follow-up). Digest is
    // the stable Next-assigned id surfaced by the production build.
    // eslint-disable-next-line no-console
    console.error("hireex.global_error", { digest: error.digest, message: error.message });
  }, [error]);

  return (
    <html lang="en">
      <body
        style={{
          fontFamily:
            "system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif",
          margin: 0,
          minHeight: "100vh",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          background: "#0a0e15",
          color: "#fbf6ed",
        }}
      >
        <div style={{ maxWidth: "32rem", padding: "2rem", textAlign: "center" }}>
          <h1 style={{ fontSize: "1.5rem", marginBottom: "0.75rem" }}>
            Something went sideways.
          </h1>
          <p style={{ opacity: 0.8, marginBottom: "1.5rem" }}>
            We hit an unexpected snag rendering this page. Try again — if it
            sticks, we&apos;re already on it.
          </p>
          <button
            type="button"
            onClick={() => reset()}
            style={{
              padding: "0.625rem 1.25rem",
              borderRadius: "9999px",
              border: "1px solid #fbf6ed",
              background: "transparent",
              color: "#fbf6ed",
              cursor: "pointer",
              fontSize: "0.95rem",
            }}
          >
            Try again
          </button>
        </div>
      </body>
    </html>
  );
}
