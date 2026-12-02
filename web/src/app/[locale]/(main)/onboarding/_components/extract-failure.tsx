/* MT-296 — recovery affordance for unreadable files.
 *
 * Mounted in place of the dropzone when autoProfile returns 422
 * (typically a scanned PDF or image-DOCX). The user gets three paths:
 *
 *   1. Pick another file — re-mounts the dropzone in its empty state.
 *   2. Paste your résumé text — the textarea content is wrapped into
 *      a synthesized text/plain File, then run through the same
 *      autoProfile route. The backend extractor handles `.txt` natively
 *      so no API change is required to ship this.
 *   3. Skip and fill in by hand — MT-905: seeds an empty profile into
 *      the parsed-review pane via onSkipToManual, satisfying the gate
 *      without requiring a file. Mirrors the dropzone's "Fill in by
 *      hand →" affordance (dropzone.tsx:191-198).
 *
 * MT-905: the `kind` prop branches headline + description copy so the
 * pane no longer hard-codes "scanned image" for every error kind. The
 * parent (onboarding-client.tsx) passes the 422 kind from the API.
 */
"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";

// MT-535: bumped from 50 KB → 200 KB. Real-world résumé exports
// (job-site profile .txt, Apple Pages, OpenOffice "save as text") regularly
// land 60-120 KB, and CJK / Cyrillic / RTL doubles the byte count of
// the same user-visible glyph count. The backend's
// ``concat_with_limit`` already truncates the tail at 60 K characters
// with a user-visible warning, so the client cap only needs to bound
// the multipart upload size — not pretend to be the model context.
const MAX_PASTE_BYTES = 200 * 1024;
// Soft "we'll truncate the tail" advisory threshold — matches the
// backend ``MAX_TOTAL_CHARS = 60_000``. ASCII roughly maps 1 byte =
// 1 char; we under-estimate slightly so multilingual users see the
// hint at the actual truncation point, not later.
const PASTE_SOFT_HINT_BYTES = 50 * 1024;

export type FailureKind =
  | "extract_empty"
  | "extract_unsupported"
  | "extract_timeout"
  | "extension_mismatch"
  | string
  | null;

function headlineCopy(kind: FailureKind): string {
  if (kind === "extract_unsupported") return "This file type isn't supported yet.";
  if (kind === "extract_timeout") return "Reading this file took too long.";
  if (kind === "extract_empty" || kind === "extension_mismatch")
    return "We couldn't find text in this file.";
  return "Couldn't read this file.";
}

function descriptionCopy(kind: FailureKind): string {
  if (kind === "extract_unsupported")
    return "Try converting to PDF or DOCX, or use one of the options below.";
  if (kind === "extract_timeout")
    return "The file may be too complex to process. Try a simpler version, or use one of the options below.";
  return "Try one of the options below.";
}

export interface ExtractFailureProps {
  /** Called with a synthesized text/plain File so the parent can hand
   *  it to the existing autoProfile route. */
  onPasteSubmit: (file: File) => void;
  /** Re-mounts the dropzone in its empty state. */
  onPickAnother: () => void;
  /** MT-905: seeds an empty profile into parsed-review, bypassing the
   *  file upload requirement. */
  onSkipToManual: () => void;
  /** True while autoProfile is in flight on the synthesized file. */
  busy?: boolean;
  /** MT-905: the 422 kind from the API, used to branch copy. */
  kind?: FailureKind;
}

export function ExtractFailure({
  onPasteSubmit,
  onPickAnother,
  onSkipToManual,
  busy = false,
  kind = null,
}: ExtractFailureProps) {
  const [text, setText] = useState("");
  const byteSize = new Blob([text]).size;
  const tooLong = byteSize > MAX_PASTE_BYTES;
  const willTruncate = byteSize > PASTE_SOFT_HINT_BYTES && !tooLong;
  const empty = text.trim().length === 0;

  return (
    <section className="grid gap-5">
      <header className="grid gap-1">
        <h1 className="text-2xl font-semibold tracking-tight">
          {headlineCopy(kind)}
        </h1>
        <p className="text-sm text-muted-foreground">
          {descriptionCopy(kind)}
        </p>
      </header>

      <div className="grid gap-3 rounded-lg border border-border bg-card px-4 py-4">
        <p className="text-sm font-medium">1. Try a different file</p>
        <Button
          type="button"
          variant="secondary"
          onClick={onPickAnother}
          disabled={busy}
          className="justify-self-start"
        >
          Pick another file
        </Button>
      </div>

      <div className="grid gap-3 rounded-lg border border-border bg-card px-4 py-4">
        <p className="text-sm font-medium">2. Paste your résumé text</p>
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={10}
          disabled={busy}
          placeholder={
            "I'm a Senior Backend Engineer with 7 years of Python " +
            "and PostgreSQL…"
          }
          className="min-h-[200px] rounded border border-border bg-background px-3 py-2 text-sm"
          aria-label="Paste résumé text"
        />
        {tooLong ? (
          <p className="text-xs text-amber-600 dark:text-amber-400">
            That&apos;s above our 200&nbsp;KB ceiling — trim it down or
            attach a file instead.
          </p>
        ) : willTruncate ? (
          <p className="text-xs text-muted-foreground">
            We&apos;ll keep the first ~60&nbsp;K characters; tail beyond
            that is dropped automatically.
          </p>
        ) : null}
        <Button
          type="button"
          onClick={() => {
            const file = new File([text], "resume.txt", {
              type: "text/plain",
            });
            onPasteSubmit(file);
          }}
          disabled={busy || empty || tooLong}
          className="justify-self-start"
        >
          {busy ? "Reading…" : "Use this text"}
        </Button>
      </div>

      <div className="grid gap-3 rounded-lg border border-border bg-card px-4 py-4">
        <p className="text-sm font-medium">3. Fill in by hand</p>
        <p className="text-sm text-muted-foreground">
          Skip the file upload and enter your details directly on the profile
          form.
        </p>
        <button
          type="button"
          onClick={onSkipToManual}
          disabled={busy}
          className="justify-self-start text-sm underline hover:text-foreground disabled:pointer-events-none disabled:opacity-50"
        >
          Skip and fill in by hand →
        </button>
      </div>
    </section>
  );
}
