"use client";

/* Drag-and-drop loader for a candidate-profile file. Accepts .toml,
   .yaml, .yml, .json via native HTML5 DnD or the hidden file input
   fallback. The dropped file is posted to
   `/settings/profile/import?apply=false`; the server returns a
   {current, proposed} pair that we render as a side-by-side diff
   dialog. Confirm → second call with apply=true which promotes the
   proposed snapshot to the live profile. */

import { useMutation } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  ApiError,
  type CandidateProfile,
  importProfile,
  type ProfileFormat,
  type ProfileImportResponse,
} from "@/lib/api";
import { cn } from "@/lib/utils";

const ACCEPT_EXT = [".toml", ".yaml", ".yml", ".json"] as const;

function formatFromName(name: string): ProfileFormat | null {
  const lower = name.toLowerCase();
  if (lower.endsWith(".toml")) return "toml";
  if (lower.endsWith(".yaml") || lower.endsWith(".yml")) return "yaml";
  if (lower.endsWith(".json")) return "json";
  return null;
}

export interface ProfileDropZoneProps {
  /** Called with the *committed* profile after the confirmation dialog
   *  resolves — i.e. after `importProfile(..., apply=true)` succeeds.
   *  Used by the form to refresh its RHF state. */
  onApplied: (profile: CandidateProfile) => void;
}

type Preview = {
  format: ProfileFormat;
  text: string;
  resp: ProfileImportResponse;
};

export function ProfileDropZone({ onApplied }: ProfileDropZoneProps) {
  const fileInput = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [preview, setPreview] = useState<Preview | null>(null);

  const previewMut = useMutation({
    mutationFn: async ({
      text,
      format,
    }: {
      text: string;
      format: ProfileFormat;
    }) => {
      const resp = await importProfile(text, format, false);
      return { text, format, resp } as Preview;
    },
    onSuccess: (p) => setPreview(p),
    onError: (err: unknown) => {
      if (err instanceof ApiError && err.status === 404) {
        toast.error(
          "Import endpoint not available (404). Run the backend migration.",
        );
        return;
      }
      toast.error(err instanceof Error ? err.message : "Import failed");
    },
  });

  const applyMut = useMutation({
    mutationFn: async (p: Preview) => {
      const resp = await importProfile(p.text, p.format, true);
      return resp;
    },
    onSuccess: (resp) => {
      toast.success("Profile applied");
      onApplied(resp.proposed);
      setPreview(null);
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Apply failed"),
  });

  const handleFile = async (file: File) => {
    const fmt = formatFromName(file.name);
    if (!fmt) {
      toast.error("Unsupported file type — use .toml, .yaml, .yml, or .json");
      return;
    }
    const text = await file.text();
    previewMut.mutate({ text, format: fmt });
  };

  return (
    <>
      <Card>
        <CardHeader>
          <CardTitle>Import profile file</CardTitle>
        </CardHeader>
        <CardContent>
          <div
            onDragOver={(e) => {
              e.preventDefault();
              setOver(true);
            }}
            onDragLeave={() => setOver(false)}
            onDrop={(e) => {
              e.preventDefault();
              setOver(false);
              const f = e.dataTransfer.files[0];
              if (f) void handleFile(f);
            }}
            className={cn(
              "flex flex-col items-center justify-center gap-2 rounded-md border-2 border-dashed px-4 py-8 text-center text-sm transition-colors",
              over
                ? "border-primary bg-primary/5 text-foreground"
                : "border-border text-muted-foreground",
            )}
          >
            <p>
              Drop a <code>.toml</code>, <code>.yaml</code>, or{" "}
              <code>.json</code> profile file here.
            </p>
            <p className="text-xs">
              You will see a diff before anything is persisted.
            </p>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={previewMut.isPending}
              onClick={() => fileInput.current?.click()}
            >
              {previewMut.isPending ? "Parsing…" : "Choose file…"}
            </Button>
            <input
              ref={fileInput}
              type="file"
              accept={ACCEPT_EXT.join(",")}
              hidden
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) void handleFile(f);
                // Reset so re-picking the same file fires onChange.
                e.target.value = "";
              }}
            />
          </div>
        </CardContent>
      </Card>

      <DiffDialog
        preview={preview}
        applying={applyMut.isPending}
        onCancel={() => setPreview(null)}
        onApply={() => preview && applyMut.mutate(preview)}
      />
    </>
  );
}

// ---------------------------------------------------------------------------
// Diff dialog — one row per sub-object, each side rendered as a <pre>.
// The proposed side is green-tinted if it differs from current, rose-
// tinted on the current side. We compare by JSON-serialised value so the
// highlight is whole-block rather than line-diff (simple + readable).
// ---------------------------------------------------------------------------

const SECTION_KEYS = [
  "identity",
  "stack",
  "geo",
  "compensation",
  "dealbreakers",
  "signals",
] as const;

function DiffDialog({
  preview,
  applying,
  onCancel,
  onApply,
}: {
  preview: Preview | null;
  applying: boolean;
  onCancel: () => void;
  onApply: () => void;
}) {
  const open = preview !== null;
  const current = preview?.resp.current ?? {};
  const proposed = preview?.resp.proposed ?? {};

  // Collect the union of keys we know how to render. Any unknown keys
  // are appended at the end so the user still sees additions from a
  // future backend version.
  const knownSet = new Set<string>(SECTION_KEYS);
  const extraKeys = [
    ...new Set([...Object.keys(current), ...Object.keys(proposed)]),
  ].filter((k) => !knownSet.has(k));
  const keys = [...SECTION_KEYS, ...extraKeys];

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (!o) onCancel();
      }}
    >
      <DialogContent className="max-w-4xl">
        <DialogHeader>
          <DialogTitle>Review profile import</DialogTitle>
          <DialogDescription>
            Nothing has been saved yet. Review the diff below and press
            Apply to overwrite the current profile.
          </DialogDescription>
        </DialogHeader>

        <div className="max-h-[60vh] overflow-y-auto rounded border border-border">
          <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)] bg-muted text-xs font-medium">
            <div className="px-3 py-1.5">Current</div>
            <div className="border-l border-border px-3 py-1.5">Proposed</div>
          </div>
          {keys.map((key) => {
            const curBlock = JSON.stringify(
              (current as Record<string, unknown>)[key] ?? null,
              null,
              2,
            );
            const propBlock = JSON.stringify(
              (proposed as Record<string, unknown>)[key] ?? null,
              null,
              2,
            );
            const changed = curBlock !== propBlock;
            return (
              <div key={key} className="border-t border-border">
                <div className="bg-muted/50 px-3 py-1 text-[11px] font-mono text-muted-foreground">
                  {key}
                  {changed ? " (changed)" : " (unchanged)"}
                </div>
                <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
                  <pre
                    className={cn(
                      "overflow-x-auto px-3 py-2 font-mono text-[11px] whitespace-pre-wrap",
                      changed &&
                        "bg-rose-50 text-rose-900 dark:bg-rose-950/40 dark:text-rose-200",
                    )}
                  >
                    {curBlock}
                  </pre>
                  <pre
                    className={cn(
                      "overflow-x-auto border-l border-border px-3 py-2 font-mono text-[11px] whitespace-pre-wrap",
                      changed &&
                        "bg-emerald-50 text-emerald-900 dark:bg-emerald-950/40 dark:text-emerald-200",
                    )}
                  >
                    {propBlock}
                  </pre>
                </div>
              </div>
            );
          })}
        </div>

        <DialogFooter>
          <Button
            type="button"
            variant="ghost"
            onClick={onCancel}
            disabled={applying}
          >
            Cancel
          </Button>
          <Button type="button" onClick={onApply} disabled={applying}>
            {applying ? "Applying…" : "Apply import"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
