/* MT-328 — GDPR Art. 15 / Art. 17 controls on /account.
 *
 * Adds two user-facing controls that v1 lacked entirely:
 *
 *   - "Download my data" → POST /api/auth/me/export, queued backend
 *     job emails a signed download link (24 h) within 24 hours.
 *   - "Delete my account" → typed-confirmation dialog, POST
 *     /api/auth/me/delete, soft-deletes (sets `users.deleted_at`),
 *     cancels active subscription, signs the user out.
 *
 * Both endpoints are rate-limited at the proxy / backend (see the
 * Acceptance criteria in the ticket). The frontend stays optimistic
 * and surfaces a toast on either path. */
"use client";

import * as React from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";

const SUPPORT_EMAIL = "support@hireex.ai";

interface Props {
  email: string | null;
}

async function postJson(
  path: string,
  body: Record<string, unknown> = {},
): Promise<Response> {
  return fetch(path, {
    method: "POST",
    cache: "no-store",
    credentials: "include",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function PrivacySection({ email }: Props) {
  const [busy, setBusy] = React.useState<"export" | "delete" | null>(null);
  const [confirming, setConfirming] = React.useState(false);
  const [confirmEmail, setConfirmEmail] = React.useState("");

  const onExport = React.useCallback(async () => {
    if (busy !== null) return;
    setBusy("export");
    try {
      const res = await postJson("/api/auth/me/export");
      if (!res.ok && res.status !== 202) {
        throw new Error(`HTTP ${res.status}`);
      }
      toast.success(
        email
          ? `Export queued — we'll email a download link to ${email} within 24 hours.`
          : "Export queued — we'll email a download link within 24 hours.",
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Try again.";
      toast.error(`Couldn't queue the export: ${msg}`);
    } finally {
      setBusy(null);
    }
  }, [busy, email]);

  const onConfirmDelete = React.useCallback(async () => {
    if (busy !== null) return;
    setBusy("delete");
    try {
      const res = await postJson("/api/auth/me/delete");
      if (!res.ok && res.status !== 202) {
        throw new Error(`HTTP ${res.status}`);
      }
      // Backend cancelled the cookie + soft-deleted; bounce to /login.
      window.location.assign("/login?deleted=1");
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Try again.";
      toast.error(`Couldn't queue the deletion: ${msg}`);
      setBusy(null);
    }
  }, [busy]);

  const canConfirmDelete =
    confirmEmail.trim().toLowerCase() === (email ?? "").toLowerCase() &&
    confirmEmail.length > 0;

  return (
    <section
      aria-labelledby="account-privacy-heading"
      className="flex flex-col gap-3 py-3"
    >
      <h3
        id="account-privacy-heading"
        className="text-sm font-medium text-foreground"
      >
        Privacy
      </h3>
      <PrivacyRow
        label="Download my data"
        helper="GDPR Art. 15 — JSON dump of your profile, applications, and billing history."
      >
        <Button
          variant="outline"
          size="sm"
          onClick={onExport}
          disabled={busy !== null}
          aria-label="Request data export"
        >
          {busy === "export" ? "Queuing…" : "Request export"}
        </Button>
      </PrivacyRow>
      <PrivacyRow
        label="Delete my account"
        helper="GDPR Art. 17 — soft-deleted now, fully erased within 30 days."
      >
        <Button
          variant="outline"
          size="sm"
          onClick={() => setConfirming(true)}
          disabled={busy !== null}
          aria-label="Delete my account"
        >
          Delete
        </Button>
      </PrivacyRow>
      <PrivacyRow label="Privacy policy" helper="What we store and why.">
        <a
          href="/privacy"
          target="_blank"
          rel="noreferrer"
          className="text-xs text-muted-foreground underline underline-offset-2 hover:text-foreground hover:no-underline"
        >
          Open
        </a>
      </PrivacyRow>
      {confirming ? (
        <DeleteDialog
          email={email}
          confirmEmail={confirmEmail}
          onConfirmEmail={setConfirmEmail}
          canConfirm={canConfirmDelete}
          busy={busy === "delete"}
          onCancel={() => {
            if (busy !== null) return;
            setConfirming(false);
            setConfirmEmail("");
          }}
          onConfirm={onConfirmDelete}
        />
      ) : null}
    </section>
  );
}

function PrivacyRow({
  label,
  helper,
  children,
}: {
  label: string;
  helper: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex items-start justify-between gap-4">
      <div className="flex flex-col">
        <span className="text-sm text-foreground">{label}</span>
        <span className="text-xs text-muted-foreground">{helper}</span>
      </div>
      <div className="flex items-center">{children}</div>
    </div>
  );
}

interface DialogProps {
  email: string | null;
  confirmEmail: string;
  onConfirmEmail: (next: string) => void;
  canConfirm: boolean;
  busy: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}

function DeleteDialog({
  email,
  confirmEmail,
  onConfirmEmail,
  canConfirm,
  busy,
  onCancel,
  onConfirm,
}: DialogProps) {
  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="delete-account-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-background/80 p-4 backdrop-blur-sm"
      onClick={(event) => {
        if (event.target === event.currentTarget && !busy) onCancel();
      }}
    >
      <div className="w-full max-w-md rounded-lg border border-border bg-background p-6 shadow-lg">
        <h2
          id="delete-account-title"
          className="text-base font-semibold text-foreground"
        >
          Delete your HireEx account?
        </h2>
        <p className="mt-2 text-sm text-muted-foreground">
          This is permanent. Your profile, applications, and saved roles
          will be erased within 30 days. Active subscriptions will be
          cancelled at the end of the current billing period — no refund
          unless requested via{" "}
          <a
            href={`mailto:${SUPPORT_EMAIL}?subject=HireEx%20refund%20request`}
            className="underline"
          >
            {SUPPORT_EMAIL}
          </a>
          .
        </p>
        <label
          htmlFor="delete-account-confirm"
          className="mt-4 block text-xs text-muted-foreground"
        >
          Type your email{email ? ` (${email})` : ""} to confirm
        </label>
        <input
          id="delete-account-confirm"
          type="email"
          autoComplete="off"
          value={confirmEmail}
          onChange={(event) => onConfirmEmail(event.target.value)}
          disabled={busy}
          className="mt-1 w-full rounded-md border border-border bg-background px-3 py-2 text-sm focus:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          aria-required="true"
        />
        <div className="mt-4 flex justify-end gap-2">
          <Button
            variant="outline"
            size="sm"
            onClick={onCancel}
            disabled={busy}
          >
            Cancel
          </Button>
          <Button
            variant="destructive"
            size="sm"
            onClick={onConfirm}
            disabled={!canConfirm || busy}
            aria-label="Confirm delete account"
          >
            {busy ? "Deleting…" : "Delete"}
          </Button>
        </div>
      </div>
    </div>
  );
}
