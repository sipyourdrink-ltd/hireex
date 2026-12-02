/* MT-808 — CSV bulk-invite sheet.
 *
 * Three states inside the sheet:
 *   1. Idle — operator picks a file. We parse the first 5 emails from
 *      the file client-side so they can sanity-check the upload before
 *      it leaves the browser.
 *   2. Confirming — total row count + confirm button.
 *   3. Result — server-side counters (accepted / inserted / already /
 *      sent) + a collapsible per-row error list. The invitations
 *      query is invalidated by the mutation hook so the table behind
 *      the sheet refreshes when the operator closes it.
 *
 * The CSV parse is intentionally tiny: split on newlines, take col 0,
 * filter empties, no quote/escape handling. The backend does the
 * proper parse (csv module + EmailStr); the client preview only
 * exists so a fat-fingered upload is caught before we send 1000 rows.
 */
"use client";

import { useTranslations } from "next-intl";
import { useState, type ChangeEvent } from "react";

import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import {
  Sheet,
  SheetClose,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from "@/components/ui/sheet";
import {
  type BulkInviteResponse,
  type InviteLocale,
  useBulkInvite,
} from "@/lib/admin";

import { countCsvRows, parseCsvEmails } from "./csv-parse";

const LOCALES: InviteLocale[] = ["en", "ru", "he"];

export function BulkInviteSheet(): React.ReactElement {
  const t = useTranslations("admin.invitations");
  const bulk = useBulkInvite();

  const [open, setOpen] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<string[]>([]);
  const [rowCount, setRowCount] = useState(0);
  const [locale, setLocale] = useState<InviteLocale>("en");
  const [sendNow, setSendNow] = useState(true);
  const [confirming, setConfirming] = useState(false);
  const [result, setResult] = useState<BulkInviteResponse | null>(null);
  const [errorsExpanded, setErrorsExpanded] = useState(false);

  function resetEverything(): void {
    setFile(null);
    setPreview([]);
    setRowCount(0);
    setConfirming(false);
    setResult(null);
    setErrorsExpanded(false);
  }

  async function onFileChange(event: ChangeEvent<HTMLInputElement>): Promise<void> {
    const next = event.target.files?.[0] ?? null;
    setFile(next);
    setResult(null);
    setConfirming(false);
    if (!next) {
      setPreview([]);
      setRowCount(0);
      return;
    }
    const text = await next.text();
    setPreview(parseCsvEmails(text, 5));
    setRowCount(countCsvRows(text));
  }

  function onSubmit(): void {
    if (!file) return;
    bulk.mutate(
      { file, params: { send_now: sendNow, preferred_locale: locale } },
      {
        onSuccess: (data) => {
          setResult(data);
          setConfirming(false);
        },
        onError: () => {
          setConfirming(false);
        },
      },
    );
  }

  return (
    <Sheet
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next) resetEverything();
      }}
    >
      <SheetTrigger asChild>
        <Button
          type="button"
          variant="outline"
          size="sm"
          data-testid="bulk-invite-open"
        >
          {t("bulk_invite_open")}
        </Button>
      </SheetTrigger>
      <SheetContent side="right" className="w-full sm:max-w-md">
        <SheetHeader>
          <SheetTitle>{t("bulk_invite_title")}</SheetTitle>
          <SheetDescription>{t("bulk_invite_subtitle")}</SheetDescription>
        </SheetHeader>

        <div className="flex flex-col gap-3 overflow-y-auto">
          {/* File picker — always visible until we have a result. */}
          {!result && (
            <>
              <label className="flex flex-col gap-1">
                <span className="text-xs font-medium text-muted-foreground">
                  {t("bulk_invite_file_label")}
                </span>
                <input
                  type="file"
                  accept=".csv,text/csv"
                  onChange={(e) => void onFileChange(e)}
                  data-testid="bulk-invite-file"
                  className="text-sm file:mr-3 file:rounded-md file:border-0 file:bg-muted file:px-3 file:py-1.5 file:text-xs file:font-medium hover:file:bg-accent"
                />
              </label>

              {file && (
                <div
                  className="rounded-md border border-border bg-muted/30 p-2 text-xs"
                  data-testid="bulk-invite-preview"
                >
                  <p className="font-medium text-muted-foreground">
                    {t("bulk_invite_preview_label", { count: rowCount })}
                  </p>
                  {preview.length === 0 ? (
                    <p className="mt-1 italic text-destructive">
                      {t("bulk_invite_preview_empty")}
                    </p>
                  ) : (
                    <ul className="mt-1 space-y-0.5 font-mono">
                      {preview.map((email, i) => (
                        <li key={`${email}-${i}`}>{email}</li>
                      ))}
                      {rowCount > preview.length && (
                        <li className="italic text-muted-foreground">
                          {t("bulk_invite_preview_more", {
                            count: rowCount - preview.length,
                          })}
                        </li>
                      )}
                    </ul>
                  )}
                </div>
              )}

              <div className="flex flex-wrap items-center gap-3">
                <label className="flex flex-col gap-1">
                  <span className="text-xs font-medium text-muted-foreground">
                    {t("invite_form_locale_label")}
                  </span>
                  <select
                    value={locale}
                    onChange={(e) =>
                      setLocale(e.target.value as InviteLocale)
                    }
                    className="h-9 min-w-[5rem] rounded-md border border-input bg-transparent px-2 text-sm shadow-xs outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    data-testid="bulk-invite-locale"
                  >
                    {LOCALES.map((l) => (
                      <option key={l} value={l}>
                        {t(`invite_form_locale_${l}`)}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="flex items-center gap-2 pt-4">
                  <Switch
                    checked={sendNow}
                    onCheckedChange={setSendNow}
                    data-testid="bulk-invite-send-now"
                    aria-label={t("invite_form_send_now_label")}
                  />
                  <span className="text-xs text-muted-foreground">
                    {t("invite_form_send_now_label")}
                  </span>
                </label>
              </div>

              {confirming && (
                <div
                  role="alert"
                  className="rounded-md border border-amber-500/40 bg-amber-500/10 p-2 text-xs"
                >
                  {t("bulk_invite_confirm_question", { count: rowCount })}
                </div>
              )}
            </>
          )}

          {/* Result panel — server counters + per-row errors. */}
          {result && (
            <div
              className="space-y-2"
              data-testid="bulk-invite-result"
            >
              <div className="grid grid-cols-2 gap-2 rounded-md border border-border bg-muted/30 p-3 text-sm">
                <Stat label={t("bulk_invite_stat_accepted")} value={result.accepted} />
                <Stat label={t("bulk_invite_stat_inserted")} value={result.inserted} />
                <Stat
                  label={t("bulk_invite_stat_already_existed")}
                  value={result.already_existed}
                />
                <Stat label={t("bulk_invite_stat_sent")} value={result.sent} />
              </div>
              {result.errors.length > 0 ? (
                <div className="rounded-md border border-destructive/40">
                  <button
                    type="button"
                    onClick={() => setErrorsExpanded((v) => !v)}
                    className="flex w-full items-center justify-between px-3 py-2 text-left text-xs font-medium text-destructive hover:bg-destructive/5"
                    data-testid="bulk-invite-errors-toggle"
                  >
                    <span>
                      {t("bulk_invite_errors_label", {
                        count: result.errors.length,
                      })}
                    </span>
                    <span aria-hidden>{errorsExpanded ? "−" : "+"}</span>
                  </button>
                  {errorsExpanded && (
                    <ul className="border-t border-destructive/40 px-3 py-2 text-xs">
                      {result.errors.map((err, i) => (
                        <li
                          key={`${err.row}-${err.email}-${i}`}
                          className="flex justify-between gap-2 py-0.5"
                        >
                          <span className="font-mono">
                            {t("bulk_invite_error_row", { row: err.row })}{" "}
                            {err.email}
                          </span>
                          <span className="text-muted-foreground">
                            {err.reason}
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              ) : (
                <p className="text-xs text-muted-foreground">
                  {t("bulk_invite_no_errors")}
                </p>
              )}
            </div>
          )}
        </div>

        <SheetFooter className="flex-row justify-end gap-2">
          {!result && (
            <>
              {confirming ? (
                <>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => setConfirming(false)}
                    disabled={bulk.isPending}
                  >
                    {t("bulk_invite_cancel")}
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    onClick={onSubmit}
                    disabled={bulk.isPending}
                    data-testid="bulk-invite-submit"
                  >
                    {bulk.isPending
                      ? t("bulk_invite_submit_pending")
                      : t("bulk_invite_confirm")}
                  </Button>
                </>
              ) : (
                <Button
                  type="button"
                  size="sm"
                  onClick={() => setConfirming(true)}
                  disabled={!file || rowCount === 0 || bulk.isPending}
                  data-testid="bulk-invite-review"
                >
                  {t("bulk_invite_review")}
                </Button>
              )}
            </>
          )}
          {result && (
            <SheetClose asChild>
              <Button type="button" size="sm" variant="outline">
                {t("bulk_invite_close")}
              </Button>
            </SheetClose>
          )}
        </SheetFooter>
      </SheetContent>
    </Sheet>
  );
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div>
      <p className="text-xs uppercase text-muted-foreground">{label}</p>
      <p className="text-xl font-semibold tabular-nums">{value}</p>
    </div>
  );
}
