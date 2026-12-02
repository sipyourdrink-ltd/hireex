/* MT-808 — single-invite inline form.
 *
 * Sits above the existing invitations table. Operator types an email
 * (+ optional note + locale + send-now toggle), hits ``Invite``, and
 * the new row optimistically prepends to the list while the server
 * round-trips. On success the toast hook in ``useCreateInvite`` fires
 * a "sent / created" notice; the UI rolls back the optimistic insert
 * if the request fails so the table never carries phantom rows.
 *
 * Email shape is validated with the same coarse regex the backend
 * uses (FastAPI's EmailStr). Surfacing a client-side error early
 * avoids a needless 400 round-trip.
 */
"use client";

import { useTranslations } from "next-intl";
import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import {
  type InviteLocale,
  useCreateInvite,
} from "@/lib/admin";

const EMAIL_RX = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const LOCALES: InviteLocale[] = ["en", "ru", "he"];

export function InviteForm(): React.ReactElement {
  const t = useTranslations("admin.invitations");
  const create = useCreateInvite();

  const [email, setEmail] = useState("");
  const [note, setNote] = useState("");
  const [locale, setLocale] = useState<InviteLocale>("en");
  const [sendNow, setSendNow] = useState(true);
  const [emailError, setEmailError] = useState<string | null>(null);

  function reset(): void {
    setEmail("");
    setNote("");
    // Keep `locale` + `sendNow` so the operator can fire several
    // invites in a row without re-flipping every toggle.
  }

  function onSubmit(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    const trimmed = email.trim();
    if (!EMAIL_RX.test(trimmed)) {
      setEmailError(t("invite_form_email_invalid"));
      return;
    }
    setEmailError(null);
    create.mutate(
      {
        email: trimmed,
        note: note.trim() || null,
        preferred_locale: locale,
        send_now: sendNow,
      },
      {
        onSuccess: () => {
          reset();
        },
      },
    );
  }

  return (
    <form
      onSubmit={onSubmit}
      className="rounded-md border border-border bg-card/40 p-3"
      aria-label={t("invite_form_aria")}
    >
      <div className="flex flex-wrap items-end gap-2">
        <label className="flex min-w-[16rem] flex-1 flex-col gap-1">
          <span className="text-xs font-medium text-muted-foreground">
            {t("invite_form_email_label")}
          </span>
          <Input
            type="email"
            required
            placeholder={t("invite_form_email_placeholder")}
            value={email}
            onChange={(e) => {
              setEmail(e.target.value);
              if (emailError) setEmailError(null);
            }}
            aria-invalid={emailError ? "true" : undefined}
            aria-describedby={emailError ? "invite-email-error" : undefined}
            data-testid="invite-form-email"
          />
          {emailError && (
            <span
              id="invite-email-error"
              className="text-xs text-destructive"
            >
              {emailError}
            </span>
          )}
        </label>
        <label className="flex min-w-[12rem] flex-1 flex-col gap-1">
          <span className="text-xs font-medium text-muted-foreground">
            {t("invite_form_note_label")}
          </span>
          <Input
            type="text"
            placeholder={t("invite_form_note_placeholder")}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            data-testid="invite-form-note"
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-xs font-medium text-muted-foreground">
            {t("invite_form_locale_label")}
          </span>
          <select
            value={locale}
            onChange={(e) => setLocale(e.target.value as InviteLocale)}
            className="h-9 min-w-[5rem] rounded-md border border-input bg-transparent px-2 text-sm shadow-xs outline-none focus-visible:ring-2 focus-visible:ring-ring"
            data-testid="invite-form-locale"
            aria-label={t("invite_form_locale_label")}
          >
            {LOCALES.map((l) => (
              <option key={l} value={l}>
                {t(`invite_form_locale_${l}`)}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-2 pb-1">
          <Switch
            checked={sendNow}
            onCheckedChange={setSendNow}
            data-testid="invite-form-send-now"
            aria-label={t("invite_form_send_now_label")}
          />
          <span className="text-xs text-muted-foreground">
            {t("invite_form_send_now_label")}
          </span>
        </label>
        <Button
          type="submit"
          size="sm"
          disabled={create.isPending}
          data-testid="invite-form-submit"
        >
          {create.isPending
            ? t("invite_form_submit_pending")
            : t("invite_form_submit")}
        </Button>
      </div>
    </form>
  );
}
