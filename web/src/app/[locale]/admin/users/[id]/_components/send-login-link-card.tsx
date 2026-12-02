/* MT-970 — admin "Send login link" card.
 *
 * Single-input form on the per-user admin page. Default recipient is
 * the target's email on file; the operator can override (when the user
 * lost the original inbox). The card surfaces the GoTrue outcome
 * verbatim — a 429 with `retry_after_s` shows up as a cooldown copy
 * rather than a silent failure. Strings come from
 * `admin.users.send_login_link.*`.
 */
"use client";

import { useTranslations } from "next-intl";
import { useState } from "react";
import { toast } from "sonner";

import { useSendLoginLink } from "@/lib/admin";

export function SendLoginLinkCard({
  userId,
  defaultEmail,
}: {
  userId: string;
  defaultEmail: string;
}): React.ReactElement {
  const t = useTranslations("admin.users.send_login_link");
  const [destination, setDestination] = useState(defaultEmail);
  const send = useSendLoginLink(userId);

  function handleSubmit(e: React.FormEvent<HTMLFormElement>): void {
    e.preventDefault();
    const trimmed = destination.trim();
    // Empty or unchanged → server falls back to target.email.
    const body =
      trimmed && trimmed !== defaultEmail
        ? { destination_email: trimmed }
        : {};
    send.mutate(body, {
      onSuccess: (data) => {
        if (data.status === "ok") {
          toast.success(t("success", { email: data.destination }));
        } else {
          toast.error(
            t("error", {
              reason: data.reason,
              cooldown: data.retry_after_s ?? "—",
            }),
          );
        }
      },
    });
  }

  return (
    <section
      aria-labelledby="send-login-link-heading"
      className="space-y-3 rounded-md border border-border bg-card p-4"
    >
      <h3
        id="send-login-link-heading"
        className="text-sm font-medium text-foreground"
      >
        {t("title")}
      </h3>
      <form onSubmit={handleSubmit} className="flex flex-wrap items-center gap-2">
        <input
          type="email"
          value={destination}
          onChange={(e) => setDestination(e.target.value)}
          placeholder={t("placeholder")}
          aria-label={t("placeholder")}
          required
          className="h-8 min-w-[18rem] flex-1 rounded-md border border-border bg-background px-2 text-sm"
        />
        <button
          type="submit"
          disabled={send.isPending}
          className="h-8 rounded-md border border-border bg-primary px-3 text-sm font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
        >
          {send.isPending ? "…" : t("button")}
        </button>
      </form>
    </section>
  );
}
