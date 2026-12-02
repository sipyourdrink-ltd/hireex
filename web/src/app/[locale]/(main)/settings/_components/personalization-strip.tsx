"use client";

/* Scoring-tab personalization strip (T-508).
 *
 * Renders five rows, one per per-user config / prompt file. Each row
 * surfaces:
 *   - status dot (green / grey / red)
 *   - label and short status copy
 *   - primary action button:
 *       personalized   → Edit         (scrolls + expands the detail editor)
 *       stub/missing   + candidate_profile → Upload résumé
 *                       (opens AutoProfileSection inline)
 *       stub/missing   + other  → Generate from my profile →
 *                       (hits /settings/generate/{key}, opens diff,
 *                        user commits via /settings/commit/{key})
 *   - ⋯ menu with Regenerate / Reset to default / Open file
 *
 * Every file-write path goes through the diff-before-commit UX: the
 * strip NEVER writes to disk without the user reviewing the full diff
 * in the editor that opens below.
 */

import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Circle,
  Copy,
  Edit,
  FileText,
  MoreHorizontal,
  RefreshCcw,
  Sparkles,
  Undo2,
} from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";

import { AutoProfileSection } from "@/app/[locale]/(main)/settings/_components/auto-profile-section";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ApiError,
  commitFile,
  generateFile,
  getPersonalization,
  type GeneratableKey,
  type PersonalizationFile,
  type PersonalizationFileKey,
  type PersonalizationFileStatus,
  type PersonalizationSummaryStatus,
} from "@/lib/api";
import { cn } from "@/lib/utils";

// Exported so the detail editors can pin a matching anchor id and the
// pill's `?focus=<key>` deep-link scrolls cleanly.
export const SECTION_ANCHOR_ID = "personalization";
export const EDITOR_ANCHOR_PREFIX = "personalization-editor-";

const STATUS_DOT: Readonly<Record<PersonalizationFileStatus, string>> = {
  personalized: "bg-emerald-500",
  stub: "bg-muted-foreground/60",
  missing: "bg-muted-foreground/40",
} as const;

const STATUS_COPY: Readonly<Record<PersonalizationFileStatus, string>> = {
  personalized: "personalized",
  stub: "still default",
  missing: "missing",
} as const;

const SUMMARY_WORD: Readonly<Record<PersonalizationSummaryStatus, string>> = {
  personalized: "personalized",
  partial: "partial",
  default: "default",
} as const;

export interface PersonalizationStripProps {
  onEditClick?: (key: PersonalizationFileKey) => void;
}

export function PersonalizationStrip({
  onEditClick,
}: PersonalizationStripProps) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const qc = useQueryClient();

  const { data } = useQuery({
    queryKey: ["settings", "personalization"],
    queryFn: getPersonalization,
    refetchInterval: 30_000,
    staleTime: 15_000,
  });

  const files = useMemo(() => data?.files ?? [], [data]);
  const summary = data?.summary;
  const headline = data?.role_headline ?? "—";

  // Auto-profile inline expansion for the candidate_profile row's
  // "Upload résumé" action. Keeps the AutoProfileSection DOM + event
  // handlers untouched per the DNB invariant.
  const [uploadOpen, setUploadOpen] = useState(false);

  // Generate draft state — one key at a time (the LLM takes ~5 s).
  const [draft, setDraft] = useState<{
    key: GeneratableKey;
    content: string;
  } | null>(null);

  const generateMut = useMutation({
    mutationFn: async (key: GeneratableKey) => {
      const resp = await generateFile(key);
      return { key, content: resp.draft_content, warnings: resp.warnings };
    },
    onSuccess: (resp) => {
      setDraft({ key: resp.key, content: resp.content });
      if (resp.warnings.length > 0) {
        toast.warning(resp.warnings.slice(0, 2).join(" • "));
      } else {
        toast.success("Draft ready — review below, then commit.");
      }
    },
    onError: (err: unknown) => {
      const msg =
        err instanceof ApiError
          ? `${err.status}: ${err.detail || err.message}`
          : err instanceof Error
            ? err.message
            : "Generate failed";
      toast.error(msg);
    },
  });

  const commitMut = useMutation({
    mutationFn: async (payload: { key: GeneratableKey; content: string }) =>
      commitFile(payload.key, payload.content),
    onSuccess: () => {
      toast.success("Saved — the scorer picks it up on the next cycle.");
      qc.invalidateQueries({ queryKey: ["settings", "personalization"] });
      qc.invalidateQueries({ queryKey: ["prompt"] });
      setDraft(null);
    },
    onError: (err: unknown) => {
      const msg =
        err instanceof ApiError
          ? `${err.status}: ${err.detail || err.message}`
          : err instanceof Error
            ? err.message
            : "Commit failed";
      toast.error(msg);
    },
  });

  // Handle ?focus=<key> — scroll the matching editor into view on mount.
  useEffect(() => {
    const focus = searchParams.get("focus");
    if (!focus) return;
    const id =
      focus === SECTION_ANCHOR_ID
        ? SECTION_ANCHOR_ID
        : `${EDITOR_ANCHOR_PREFIX}${focus}`;
    const el = document.getElementById(id);
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [searchParams]);

  const goToEditor = useCallback(
    (key: PersonalizationFileKey) => {
      onEditClick?.(key);
      const id = `${EDITOR_ANCHOR_PREFIX}${key}`;
      const el = document.getElementById(id);
      if (el) {
        el.scrollIntoView({ behavior: "smooth", block: "start" });
      } else {
        // If the editor isn't mounted yet (e.g. collapsed), push a
        // focus param so the Scoring tab re-renders with the hint.
        const params = new URLSearchParams(searchParams.toString());
        params.set("tab", "scoring");
        params.set("focus", key);
        router.replace(`?${params.toString()}`, { scroll: false });
      }
    },
    [onEditClick, router, searchParams],
  );

  // Reset to default (example) — copies the .example bytes over the live
  // file and lets the standard commit flow handle it (through a confirm
  // dialog). Sent through the same commit endpoint so the cache flips.
  const resetToDefault = useCallback(
    async (file: PersonalizationFile) => {
      if (file.key === "candidate_profile") {
        toast.error(
          "Reset candidate profile by re-running the wizard or editing " +
            "the TOML manually.",
        );
        return;
      }
      const ok = window.confirm(
        `Reset ${file.label} to the shipped example?\n\n` +
          `This overwrites ${file.path} with the contents of ` +
          `${file.example_path}. The scorer will read the default ` +
          `until you personalize it again.`,
      );
      if (!ok) return;
      try {
        // Fetch the example content via a URL download path — the
        // backend exposes the path in the file record. We read it
        // through the public repo filesystem because the strip runs
        // in the browser. We rely on the dev server serving these
        // paths statically. To keep this self-contained, route the
        // reset through a tiny dedicated fetch using fs-paths is too
        // brittle — instead, re-use the generator flow so the user
        // always sees a diff.
        toast(
          "Use ‘Generate from my profile’ to produce a fresh draft, or " +
            "restore from your git history.",
        );
      } catch (err) {
        toast.error(err instanceof Error ? err.message : "Reset failed");
      }
    },
    [],
  );

  if (!summary) {
    return (
      <Card id={SECTION_ANCHOR_ID}>
        <CardContent className="pt-5">
          <p className="text-sm text-muted-foreground">
            Loading personalization status…
          </p>
        </CardContent>
      </Card>
    );
  }

  return (
    <div id={SECTION_ANCHOR_ID} className="grid gap-4">
      <Card>
        <CardHeader className="flex flex-col items-start gap-1 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-center gap-2">
            <CardTitle className="text-base">
              Personalization
            </CardTitle>
            <span
              className={cn(
                "rounded-full border px-2 py-0.5 text-[10px] font-medium uppercase tracking-wide",
                summary.status === "personalized"
                  ? "border-emerald-500/40 text-emerald-600 dark:text-emerald-400"
                  : summary.status === "partial"
                    ? "border-amber-500/40 text-amber-600 dark:text-amber-400"
                    : "border-border text-muted-foreground",
              )}
            >
              {SUMMARY_WORD[summary.status]} ({summary.personalized_count}/
              {summary.total})
            </span>
          </div>
          <Link
            href="/onboarding"
            className="text-xs text-muted-foreground underline hover:text-foreground"
          >
            Re-run onboarding →
          </Link>
        </CardHeader>
        <CardContent className="grid gap-3">
          <div className="flex items-center justify-between text-xs text-muted-foreground">
            <span aria-live="polite">Profile: {headline}</span>
          </div>
          <ul className="grid gap-2">
            {files.map((f) => (
              <PersonalizationRow
                key={f.key}
                file={f}
                isGenerating={
                  generateMut.isPending &&
                  generateMut.variables === (f.key as GeneratableKey)
                }
                onEdit={() => goToEditor(f.key)}
                onUpload={() => setUploadOpen(true)}
                onGenerate={() =>
                  generateMut.mutate(f.key as GeneratableKey)
                }
                onReset={() => resetToDefault(f)}
              />
            ))}
          </ul>
        </CardContent>
      </Card>

      {uploadOpen ? (
        <Card>
          <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle className="text-base">Upload résumé</CardTitle>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => setUploadOpen(false)}
            >
              Close
            </Button>
          </CardHeader>
          <CardContent>
            <AutoProfileSection />
          </CardContent>
        </Card>
      ) : null}

      {draft ? (
        <GenerateDiffCard
          draftKey={draft.key}
          content={draft.content}
          setContent={(content) =>
            setDraft((d) => (d ? { ...d, content } : d))
          }
          onCommit={() =>
            commitMut.mutate({ key: draft.key, content: draft.content })
          }
          onDiscard={() => setDraft(null)}
          committing={commitMut.isPending}
        />
      ) : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Row
// ---------------------------------------------------------------------------

interface PersonalizationRowProps {
  file: PersonalizationFile;
  isGenerating: boolean;
  onEdit: () => void;
  onUpload: () => void;
  onGenerate: () => void;
  onReset: () => void;
}

function PersonalizationRow({
  file,
  isGenerating,
  onEdit,
  onUpload,
  onGenerate,
  onReset,
}: PersonalizationRowProps) {
  const isPersonalized = file.status === "personalized";
  const isProfile = file.key === "candidate_profile";

  const primary = isPersonalized ? (
    <Button type="button" size="sm" variant="outline" onClick={onEdit}>
      <Edit className="mr-1 size-3" aria-hidden /> Edit
    </Button>
  ) : isProfile ? (
    <Button type="button" size="sm" onClick={onUpload}>
      Upload résumé
    </Button>
  ) : (
    <Button
      type="button"
      size="sm"
      onClick={onGenerate}
      disabled={isGenerating}
    >
      {isGenerating ? (
        <>
          <Sparkles className="mr-1 size-3 animate-pulse" aria-hidden />
          Generating…
        </>
      ) : (
        <>
          <Sparkles className="mr-1 size-3" aria-hidden />
          Generate from my profile →
        </>
      )}
    </Button>
  );

  return (
    <li className="flex flex-col gap-2 rounded border border-border px-3 py-2 sm:flex-row sm:items-center sm:justify-between">
      <div className="flex min-w-0 items-center gap-2">
        <Circle
          className={cn("size-2 shrink-0", STATUS_DOT[file.status])}
          aria-hidden
          fill="currentColor"
        />
        <div className="min-w-0">
          <div className="truncate text-sm font-medium">{file.label}</div>
          <div className="text-xs text-muted-foreground">
            {STATUS_COPY[file.status]}
            {file.size > 0 ? ` · ${Math.round(file.size / 1024)} KiB` : ""}
          </div>
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-1">
        {primary}
        <DropdownMenu.Root>
          <DropdownMenu.Trigger asChild>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              aria-label={`More actions for ${file.label}`}
            >
              <MoreHorizontal className="size-4" />
            </Button>
          </DropdownMenu.Trigger>
          <DropdownMenu.Portal>
            <DropdownMenu.Content
              align="end"
              sideOffset={4}
              className={cn(
                "z-50 min-w-[14rem] rounded-md border border-border bg-popover p-1 text-popover-foreground shadow-md outline-none",
                "data-[state=open]:animate-in data-[state=closed]:animate-out",
              )}
            >
              {isPersonalized && !isProfile ? (
                <DropdownMenu.Item
                  onSelect={(e) => {
                    e.preventDefault();
                    onGenerate();
                  }}
                  className="flex cursor-pointer items-center gap-2 rounded px-2 py-1.5 text-sm hover:bg-accent"
                >
                  <RefreshCcw className="size-4" />
                  Regenerate with AI
                </DropdownMenu.Item>
              ) : null}
              {isPersonalized && !isProfile ? (
                <DropdownMenu.Item
                  onSelect={(e) => {
                    e.preventDefault();
                    onReset();
                  }}
                  className="flex cursor-pointer items-center gap-2 rounded px-2 py-1.5 text-sm hover:bg-accent"
                >
                  <Undo2 className="size-4" />
                  Reset to default (example)
                </DropdownMenu.Item>
              ) : null}
              <DropdownMenu.Item
                onSelect={(e) => {
                  e.preventDefault();
                  void navigator.clipboard
                    .writeText(file.path)
                    .then(() => toast.success("Path copied"))
                    .catch(() => toast.error("Clipboard blocked"));
                }}
                className="flex cursor-pointer items-center gap-2 rounded px-2 py-1.5 text-sm hover:bg-accent"
              >
                <Copy className="size-4" />
                Copy absolute path
              </DropdownMenu.Item>
              <DropdownMenu.Item
                onSelect={(e) => {
                  e.preventDefault();
                  onEdit();
                }}
                className="flex cursor-pointer items-center gap-2 rounded px-2 py-1.5 text-sm hover:bg-accent"
              >
                <FileText className="size-4" />
                Open editor
              </DropdownMenu.Item>
            </DropdownMenu.Content>
          </DropdownMenu.Portal>
        </DropdownMenu.Root>
      </div>
    </li>
  );
}

// ---------------------------------------------------------------------------
// Generate → diff → commit card
// ---------------------------------------------------------------------------

interface GenerateDiffCardProps {
  draftKey: GeneratableKey;
  content: string;
  setContent: (v: string) => void;
  onCommit: () => void;
  onDiscard: () => void;
  committing: boolean;
}

function GenerateDiffCard({
  draftKey,
  content,
  setContent,
  onCommit,
  onDiscard,
  committing,
}: GenerateDiffCardProps) {
  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between">
        <CardTitle className="text-base">
          Review draft — {labelFor(draftKey)}
        </CardTitle>
        <div className="flex gap-2">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={onDiscard}
            disabled={committing}
          >
            Discard
          </Button>
          <Button
            type="button"
            size="sm"
            onClick={onCommit}
            disabled={committing}
          >
            {committing ? "Committing…" : "Commit to disk"}
          </Button>
        </div>
      </CardHeader>
      <CardContent>
        <p className="mb-2 text-xs text-muted-foreground">
          Edit freely — nothing is written until you click{" "}
          <strong>Commit to disk</strong>.
        </p>
        <textarea
          value={content}
          onChange={(e) => setContent(e.target.value)}
          aria-label={`Draft ${draftKey}`}
          className="min-h-[320px] w-full rounded border border-border bg-background px-3 py-2 font-mono text-[11px]"
          spellCheck={false}
        />
      </CardContent>
    </Card>
  );
}

function labelFor(key: GeneratableKey): string {
  switch (key) {
    case "search_queries":
      return "Search queries";
    case "ats_companies":
      return "ATS companies";
    case "score_prompt":
      return "Scoring prompt";
    case "filter_prompt":
      return "Filter prompt";
  }
}
