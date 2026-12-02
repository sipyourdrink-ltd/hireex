/* MT-290 + MT-295 + MT-297 — single-page onboarding dropzone.
 *
 * The user lands here, drops a résumé, and the parent runs autoProfile.
 * Unlike the deleted 5-step wizard there is:
 *   - no Stepper pill row (MT-290)
 *   - no "Skip — I'll set up by hand" button (MT-295)
 *   - no per-file opt-out checkboxes (MT-291)
 *
 * MT-297 — touch surface. We branch on (pointer: coarse) so phones get
 * a real primary button instead of "Drop résumé here" copy. The drop
 * target is preserved on coarse devices for the rare touchscreen-laptop
 * but the visible affordance is the button.
 */
"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

// MT-95: caps mirror ``api/routes/auto_profile.py``
// (``MAX_BYTES_PER_FILE`` / ``MAX_BYTES_TOTAL`` / ``MAX_FILES``). The
// classify_archetype route picks up the same 10 MiB ceiling so the
// parallel ``Promise.allSettled`` does not half-fail on a 6+ MiB file;
// RTF is in both ACCEPT and the extractor's ``SUPPORTED_SUFFIXES``.
const ACCEPT = ".pdf,.docx,.rtf,.md,.txt" as const;
const MAX_FILES = 6;
const MAX_BYTES = 10 * 1024 * 1024;
const MAX_TOTAL_BYTES = 10 * 1024 * 1024;

export interface DropzoneProps {
  /** Called with the pre-validated file list once the user picks/drops.
   *  Validation (size, count, extension) lives here so the parent only
   *  ever sees a clean payload. */
  onFiles: (files: File[]) => void;
  /** Validation errors surface as inline copy below the zone instead of
   *  toasts so mobile users keep the picker context. */
  onError: (message: string) => void;
  /** True while a network call is in flight; we disable the picker so a
   *  rapid double-pick can't fire a second autoProfile call. */
  busy?: boolean;
}

export function Dropzone({ onFiles, onError, busy = false }: DropzoneProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [coarse, setCoarse] = useState(false);

  // Default to "fine" so the SSR render matches the desktop majority,
  // then re-evaluate after hydration.
  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return;
    const mq = window.matchMedia("(pointer: coarse)");
    const apply = () => setCoarse(mq.matches);
    apply();
    mq.addEventListener("change", apply);
    return () => mq.removeEventListener("change", apply);
  }, []);

  const validate = useCallback(
    (incoming: FileList | File[]) => {
      const accepted: File[] = [];
      const errors: string[] = [];
      const all = Array.from(incoming);
      // MT-95: hard reject + name dropped files instead of silently
      // truncating with ``accepted.length = MAX_FILES``. Naming the
      // dropped files tells the user exactly which uploads were ignored.
      if (all.length > MAX_FILES) {
        const dropped = all.slice(MAX_FILES).map((f) => f.name).join(", ");
        errors.push(`Max ${MAX_FILES} files — dropped: ${dropped}`);
      }
      let totalBytes = 0;
      for (const f of all.slice(0, MAX_FILES)) {
        const lower = f.name.toLowerCase();
        if (
          !lower.endsWith(".pdf") &&
          !lower.endsWith(".docx") &&
          !lower.endsWith(".rtf") &&
          !lower.endsWith(".md") &&
          !lower.endsWith(".txt")
        ) {
          errors.push(`${f.name}: unsupported type`);
          continue;
        }
        if (f.size > MAX_BYTES) {
          errors.push(`${f.name}: exceeds 10 MiB cap`);
          continue;
        }
        if (totalBytes + f.size > MAX_TOTAL_BYTES) {
          errors.push(`${f.name}: total exceeds 10 MiB across files`);
          continue;
        }
        totalBytes += f.size;
        accepted.push(f);
      }
      if (errors.length > 0) onError(errors.join(" - "));
      if (accepted.length > 0) onFiles(accepted);
    },
    [onFiles, onError],
  );

  const openPicker = () => {
    if (!busy) inputRef.current?.click();
  };

  return (
    <section className="grid gap-4">
      <header className="grid gap-1">
        <h1 className="text-2xl font-semibold tracking-tight">
          Drop your résumé. We&apos;ll do the rest.
        </h1>
        <p className="text-sm text-muted-foreground">
          PDF, DOCX, RTF, MD, or TXT. Up to 10 MiB total.
        </p>
      </header>
      <div
        role="button"
        tabIndex={0}
        aria-label="Résumé drop zone"
        aria-disabled={busy}
        onDragOver={(e) => {
          e.preventDefault();
          if (!busy) setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setOver(false);
          if (busy) return;
          if (e.dataTransfer.files.length > 0) validate(e.dataTransfer.files);
        }}
        onClick={openPicker}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") openPicker();
        }}
        className={cn(
          "flex min-h-[220px] cursor-pointer flex-col items-center justify-center gap-3 rounded-lg border-2 border-dashed p-8 text-center transition-colors",
          over
            ? "border-[var(--tier-next)] bg-[var(--tier-next)]/10 text-foreground"
            : "border-border text-muted-foreground hover:border-[var(--tier-next)]/60 hover:text-foreground",
          busy && "pointer-events-none opacity-50",
        )}
      >
        <span aria-hidden className="text-2xl">
          📄
        </span>
        {coarse ? (
          <>
            <Button
              type="button"
              size="lg"
              className="min-h-[48px] px-6"
              onClick={(e) => {
                e.stopPropagation();
                openPicker();
              }}
            >
              Choose your résumé
            </Button>
            <p className="text-xs">PDF, DOCX, RTF, MD, or TXT</p>
          </>
        ) : (
          <>
            <p className="text-base font-medium text-foreground">
              Drop your résumé here
            </p>
            <p className="text-xs">or click to pick a file</p>
          </>
        )}
        <input
          ref={inputRef}
          type="file"
          accept={ACCEPT}
          multiple
          hidden
          onChange={(e) => {
            if (e.target.files) validate(e.target.files);
            e.target.value = "";
          }}
        />
      </div>
      {/* MT-295: secondary, low-emphasis fallback. The dropzone is the
        * only visual call to action; this link routes to the manual
        * fill-in-by-hand path on the same single-page onboarding
        * surface. MT-939: was ``/settings/profile?initial=blank`` —
        * that route was deleted in T-508 along with the "Profile &
        * onboarding" tab and the link 404'd for every user without a
        * résumé. The onboarding client now reads ``?initial=blank``
        * and seeds an empty profile straight into the parsed-review
        * pane. */}
      <p className="text-center text-xs text-muted-foreground">
        No résumé yet?{" "}
        <a
          href="/onboarding?initial=blank"
          className="underline hover:text-foreground"
        >
          Fill in by hand →
        </a>
      </p>
    </section>
  );
}
