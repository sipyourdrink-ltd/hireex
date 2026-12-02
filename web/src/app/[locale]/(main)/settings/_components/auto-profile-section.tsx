"use client";

/* Auto-profile: drag resumes → LLM-drafted CandidateProfile → diff →
   commit. Strictly optional UI sitting alongside the manual editor; the
   existing TOML editing flow stays intact. Wired to the backend at
   /settings/auto_profile + /settings/commit_profile.

   Shape:
   1. Drag-drop zone (pdf/docx/md/txt, up to 6 files, 5 MiB each).
   2. "Draft profile" button kicks off the LLM round-trip.
   3. Result panel: section-by-section diff of current vs draft, each
      side as a JSON <textarea> the user can edit.
   4. "Apply to profile" commits + re-fetches /settings/profile.
   5. "Discard" wipes the panel.                                        */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ApiError,
  autoProfile,
  type AutoProfileResponse,
  type CandidateProfile,
  commitProfile,
  getProfile,
} from "@/lib/api";
import { cn } from "@/lib/utils";

// ---------------------------------------------------------------------------
// Limits — must mirror api/routes/auto_profile.py. Client-side guards keep
// the 5 MiB / 6-file constraint from requiring a round-trip for trivial
// user errors. Backend still validates defensively.
// ---------------------------------------------------------------------------

const MAX_FILES = 6;
const MAX_BYTES_PER_FILE = 5 * 1024 * 1024;
const ACCEPT = ".pdf,.docx,.md,.txt" as const;
const SUPPORTED_SUFFIXES = [".pdf", ".docx", ".md", ".txt"] as const;

// Sections we split the diff by. Matches the top-level keys on the
// Pydantic `CandidateProfile` schema. Any extra keys the server emits
// get appended at the end so UI forwards-compat survives a schema bump.
const KNOWN_SECTIONS = [
  "candidateProfile",
  "core",
  "secondary",
  "exploratory",
  "transferable_skills",
  "management",
  "hard_no",
  "preferences",
  "weights",
  "personality",
  "skill_levels",
  "experience_history",
  "education_certs",
  "psych_traits",
  "filters",
  "constraints",
  "avoid_stack",
  "domain_focus",
] as const;

type ProfileDict = Record<string, unknown>;

// Each section carries its raw JSON text so the textarea edits never
// lose whitespace/order. Parsing back to objects only happens on commit.
type EditableSections = Record<string, string>;

function stringifySection(value: unknown): string {
  return JSON.stringify(value ?? null, null, 2);
}

function allKeys(a: ProfileDict, b: ProfileDict): string[] {
  const known = new Set<string>(KNOWN_SECTIONS);
  const extras = Array.from(
    new Set([...Object.keys(a), ...Object.keys(b)]),
  ).filter((k) => !known.has(k));
  return [...KNOWN_SECTIONS, ...extras];
}

function toEditable(profile: CandidateProfile): EditableSections {
  const out: EditableSections = {};
  const keys = allKeys({}, profile as ProfileDict);
  for (const k of keys) {
    out[k] = stringifySection((profile as ProfileDict)[k]);
  }
  return out;
}

function isSupported(name: string): boolean {
  const lower = name.toLowerCase();
  return SUPPORTED_SUFFIXES.some((suffix) => lower.endsWith(suffix));
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export function AutoProfileSection() {
  const qc = useQueryClient();
  const { data: currentProfile } = useQuery({
    queryKey: ["settings", "profile"],
    queryFn: getProfile,
  });

  const fileInput = useRef<HTMLInputElement>(null);
  const [picked, setPicked] = useState<File[]>([]);
  const [over, setOver] = useState(false);
  const [draft, setDraft] = useState<AutoProfileResponse | null>(null);
  const [editDraft, setEditDraft] = useState<EditableSections>({});
  const [editCurrent, setEditCurrent] = useState<EditableSections>({});

  const draftMut = useMutation({
    mutationFn: autoProfile,
    onSuccess: (resp) => {
      setDraft(resp);
      setEditDraft(toEditable(resp.draft_profile));
      setEditCurrent(toEditable((currentProfile ?? {}) as CandidateProfile));
      if (resp.warnings.length > 0) {
        toast.warning("Draft ready — with warnings", {
          description: resp.warnings.slice(0, 2).join(" • "),
        });
      } else {
        toast.success("Draft profile ready");
      }
    },
    onError: (err: unknown) => {
      const msg =
        err instanceof ApiError
          ? `${err.status}: ${err.detail || err.message}`
          : err instanceof Error
            ? err.message
            : "Draft failed";
      toast.error(msg);
    },
  });

  const applyMut = useMutation({
    mutationFn: (p: CandidateProfile) => commitProfile(p),
    onSuccess: () => {
      toast.success(
        "Profile updated — scoring on next tick picks it up.",
      );
      qc.invalidateQueries({ queryKey: ["settings", "profile"] });
      qc.invalidateQueries({ queryKey: ["settings"] });
      setDraft(null);
      setPicked([]);
      setEditDraft({});
      setEditCurrent({});
    },
    onError: (err: unknown) => {
      toast.error(err instanceof Error ? err.message : "Apply failed");
    },
  });

  const handleFiles = useCallback((incoming: FileList | File[]) => {
    const list = Array.from(incoming);
    const accepted: File[] = [];
    const errors: string[] = [];
    for (const f of list) {
      if (!isSupported(f.name)) {
        errors.push(`${f.name}: unsupported type`);
        continue;
      }
      if (f.size > MAX_BYTES_PER_FILE) {
        errors.push(`${f.name}: exceeds 5 MiB cap`);
        continue;
      }
      accepted.push(f);
    }
    if (accepted.length > MAX_FILES) {
      errors.push(`Max ${MAX_FILES} files per request`);
      accepted.length = MAX_FILES;
    }
    if (errors.length > 0) {
      toast.error(errors.join(" • "));
    }
    if (accepted.length > 0) {
      setPicked(accepted);
    }
  }, []);

  const handleDrop = useCallback(
    (e: React.DragEvent<HTMLDivElement>) => {
      e.preventDefault();
      setOver(false);
      if (e.dataTransfer.files.length > 0) {
        handleFiles(e.dataTransfer.files);
      }
    },
    [handleFiles],
  );

  const handlePick = useCallback(
    (e: React.ChangeEvent<HTMLInputElement>) => {
      if (e.target.files) handleFiles(e.target.files);
      // Reset so picking the same file again re-fires onChange.
      e.target.value = "";
    },
    [handleFiles],
  );

  const onDraft = useCallback(() => {
    if (picked.length === 0) {
      toast.error("Pick a resume first.");
      return;
    }
    draftMut.mutate(picked);
  }, [draftMut, picked]);

  const onApply = useCallback(() => {
    // Parse each edited section back to JSON; on any parse error we stop
    // and surface the offending key so the user knows where to look.
    const merged: ProfileDict = {};
    for (const [key, raw] of Object.entries(editDraft)) {
      if (!raw.trim()) {
        merged[key] = null;
        continue;
      }
      try {
        merged[key] = JSON.parse(raw) as unknown;
      } catch (err) {
        toast.error(
          `Invalid JSON in "${key}": ${err instanceof Error ? err.message : err}`,
        );
        return;
      }
    }
    applyMut.mutate(merged as CandidateProfile);
  }, [applyMut, editDraft]);

  const onDiscard = useCallback(() => {
    setDraft(null);
    setPicked([]);
    setEditDraft({});
    setEditCurrent({});
  }, []);

  const keys = useMemo(
    () =>
      draft
        ? allKeys(
            (currentProfile ?? {}) as ProfileDict,
            draft.draft_profile as ProfileDict,
          )
        : [],
    [draft, currentProfile],
  );

  const pulseColour =
    draftMut.isPending
      ? "bg-sky-500 animate-pulse"
      : applyMut.isPending
        ? "bg-emerald-500 animate-pulse"
        : "bg-transparent";

  return (
    <div className="grid gap-4">
      <Card>
        <CardHeader>
          <CardTitle>Auto-draft profile from a résumé</CardTitle>
        </CardHeader>
        <CardContent className="grid gap-3">
          <p className="text-xs text-muted-foreground">
            Drop a resume (PDF / DOCX / MD / TXT) — optionally a few files
            together — and an LLM drafts a {" "}
            <code>CandidateProfile</code> from it. You review the diff,
            tweak, and apply. Fully optional — you can still edit the
            profile by hand in <code>config/candidate_profile.toml</code>{" "}
            or the <strong>[Profile]</strong> editor above.
          </p>

          <div
            role="button"
            tabIndex={0}
            aria-label="Resume drop zone"
            onDragOver={(e) => {
              e.preventDefault();
              setOver(true);
            }}
            onDragLeave={() => setOver(false)}
            onDrop={handleDrop}
            onClick={() => fileInput.current?.click()}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                fileInput.current?.click();
              }
            }}
            className={cn(
              "flex cursor-pointer flex-col items-center justify-center gap-2 rounded-md border-2 border-dashed px-4 py-8 text-center text-sm transition-colors",
              over
                ? "border-primary bg-primary/5 text-foreground"
                : "border-border text-muted-foreground",
            )}
          >
            <p>
              Drop resume files here, or press to pick from disk.
            </p>
            <p className="text-xs">
              Up to {MAX_FILES} files • 5 MiB each • .pdf / .docx / .md /
              .txt
            </p>
            <input
              ref={fileInput}
              type="file"
              accept={ACCEPT}
              multiple
              hidden
              onChange={handlePick}
            />
          </div>

          {picked.length > 0 ? (
            <ul className="grid gap-1 rounded border border-border bg-muted/30 px-3 py-2 text-xs">
              {picked.map((f) => (
                <li key={f.name} className="font-mono">
                  {f.name}{" "}
                  <span className="text-muted-foreground">
                    ({Math.round(f.size / 1024)} KiB)
                  </span>
                </li>
              ))}
            </ul>
          ) : null}

          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
            <Button
              type="button"
              onClick={onDraft}
              disabled={draftMut.isPending || picked.length === 0}
            >
              {draftMut.isPending ? "Drafting…" : "Draft profile"}
            </Button>
            {draft ? (
              <>
                <Button
                  type="button"
                  variant="outline"
                  onClick={onApply}
                  disabled={applyMut.isPending}
                >
                  {applyMut.isPending
                    ? "Applying…"
                    : "Apply to profile"}
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  onClick={onDiscard}
                  disabled={applyMut.isPending}
                >
                  Discard
                </Button>
              </>
            ) : null}
            <div
              aria-hidden="true"
              className={cn(
                "h-1 flex-1 rounded-full sm:max-w-xs",
                pulseColour,
              )}
            />
          </div>

          {draft ? (
            <p className="text-xs text-muted-foreground">
              Model: <code>{draft.model_used}</code> • tokens ~
              {draft.token_cost}
              {draft.warnings.length > 0 ? (
                <> • warnings: {draft.warnings.length}</>
              ) : null}
            </p>
          ) : null}
        </CardContent>
      </Card>

      {draft ? (
        <Card>
          <CardHeader>
            <CardTitle>Review & edit draft</CardTitle>
          </CardHeader>
          <CardContent className="grid gap-3">
            <div className="grid grid-cols-[minmax(0,1fr)] gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
              <div className="rounded border border-border">
                <div className="bg-muted px-3 py-1.5 text-xs font-medium">
                  Current
                </div>
              </div>
              <div className="rounded border border-border">
                <div className="bg-muted px-3 py-1.5 text-xs font-medium">
                  Draft (editable)
                </div>
              </div>
            </div>
            {keys.map((k) => {
              const cur = editCurrent[k] ?? stringifySection(null);
              const pro = editDraft[k] ?? stringifySection(null);
              const changed = cur !== pro;
              return (
                <div
                  key={k}
                  className="grid grid-cols-[minmax(0,1fr)] gap-0 rounded border border-border sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]"
                >
                  <div className="col-span-full bg-muted/50 px-3 py-1 font-mono text-[11px] text-muted-foreground">
                    {k}
                    {changed ? " (changed)" : " (unchanged)"}
                  </div>
                  <textarea
                    value={cur}
                    readOnly
                    aria-label={`Current ${k}`}
                    className={cn(
                      "min-h-24 resize-y overflow-x-auto px-3 py-2 font-mono text-[11px]",
                      "bg-background text-foreground",
                      changed
                        ? "bg-rose-50 text-rose-900 dark:bg-rose-950/40 dark:text-rose-200"
                        : "",
                    )}
                  />
                  <textarea
                    value={pro}
                    onChange={(e) =>
                      setEditDraft((prev) => ({
                        ...prev,
                        [k]: e.target.value,
                      }))
                    }
                    aria-label={`Draft ${k}`}
                    className={cn(
                      "min-h-24 resize-y overflow-x-auto border-t border-border px-3 py-2 font-mono text-[11px] sm:border-t-0 sm:border-l",
                      "bg-background text-foreground",
                      changed
                        ? "bg-emerald-50 text-emerald-900 dark:bg-emerald-950/40 dark:text-emerald-200"
                        : "",
                    )}
                  />
                </div>
              );
            })}

            {draft.warnings.length > 0 ? (
              <div className="rounded border border-amber-400/50 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-700/40 dark:bg-amber-950/40 dark:text-amber-200">
                <strong>Extractor warnings:</strong>
                <ul className="mt-1 list-disc pl-5">
                  {draft.warnings.map((w) => (
                    <li key={w}>{w}</li>
                  ))}
                </ul>
              </div>
            ) : null}
          </CardContent>
        </Card>
      ) : null}
    </div>
  );
}
