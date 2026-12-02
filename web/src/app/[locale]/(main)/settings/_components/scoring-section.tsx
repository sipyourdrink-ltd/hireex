"use client";

/* Scoring tab for /settings (T-508 rework).
 *
 * Now the single home for all profile-related configuration, collapsing
 * the former "Profile & onboarding" tab. Layout, top to bottom:
 *
 *   1. PersonalizationStrip — the five-row truth panel.
 *   2. Candidate profile (visual editor via ProfileForm).
 *   3. Scoring prompt editor   (id=personalization-editor-score_prompt)
 *   4. Filter prompt editor    (id=personalization-editor-filter_prompt)
 *   5. Search queries editor   (id=personalization-editor-search_queries)
 *   6. ATS companies editor    (id=personalization-editor-ats_companies)
 *   7. Archetype (advanced)    — radio, collapsed by default.
 *   8. Scoring overrides (advanced) — appended below the resolver output.
 *
 * Each editor lands an id that matches ``personalization-editor-<key>``
 * so the pill's ``?focus=<key>`` deep link scrolls straight to the
 * right spot. Every section header carries a status chip mirroring the
 * strip's dot+status copy so a user scrolled past the strip still
 * knows which file they are editing.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import dynamic from "next/dynamic";
import { useTheme } from "next-themes";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { CollapsibleAdvanced } from "@/components/ui/collapsible-advanced";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import {
  ApiError,
  ARCHETYPE_LABELS,
  type ArchetypeSlug,
  commitFile,
  getOnboarding,
  getOverrides,
  getPersonalization,
  getPersonalizationFile,
  type PersonalizationFileKey,
  type PersonalizationFileStatus,
  putOnboarding,
  saveOverrides,
} from "@/lib/api";
import { cn } from "@/lib/utils";

import {
  EDITOR_ANCHOR_PREFIX,
  PersonalizationStrip,
} from "./personalization-strip";
import { ProfileForm } from "./profile-form";
import { useSettingsReadOnly } from "./read-only-context";

const READ_ONLY_TITLE = "View-only — admins write";

const MonacoEditor = dynamic(() => import("@monaco-editor/react"), {
  ssr: false,
});

const ARCHETYPE_OPTIONS: ArchetypeSlug[] = [
  "ai_engineer",
  "devops",
  "backend",
  "sysadmin",
  "data_engineer",
  "frontend",
];

const STATUS_CHIP_CLASSES: Readonly<Record<PersonalizationFileStatus, string>> = {
  personalized: "border-emerald-500/40 text-emerald-600 dark:text-emerald-400",
  stub: "border-border text-muted-foreground",
  missing: "border-rose-500/40 text-rose-600 dark:text-rose-400",
} as const;

const STATUS_CHIP_COPY: Readonly<Record<PersonalizationFileStatus, string>> = {
  personalized: "personalized",
  stub: "still default",
  missing: "missing",
} as const;

function StatusChip({ status }: { status: PersonalizationFileStatus }) {
  return (
    <span
      className={cn(
        "rounded-full border px-2 py-0.5 text-[10px] font-medium uppercase tracking-wide",
        STATUS_CHIP_CLASSES[status],
      )}
    >
      {STATUS_CHIP_COPY[status]}
    </span>
  );
}

export interface ScoringSectionProps {
  prompt: string;
  setPrompt: (v: string) => void;
  filterPrompt: string;
  setFilterPrompt: (v: string) => void;
  promptReady: boolean;
  filterPromptReady: boolean;
  promptPending: boolean;
  filterPromptPending: boolean;
  onSavePrompt: () => void;
  onSaveFilterPrompt: () => void;
  savingPrompt: boolean;
  savingFilterPrompt: boolean;
}

export function ScoringSection({
  prompt,
  setPrompt,
  filterPrompt,
  setFilterPrompt,
  promptReady,
  filterPromptReady,
  promptPending,
  filterPromptPending,
  onSavePrompt,
  onSaveFilterPrompt,
  savingPrompt,
  savingFilterPrompt,
}: ScoringSectionProps) {
  const { resolvedTheme } = useTheme();
  const qc = useQueryClient();
  const monacoTheme = resolvedTheme === "dark" ? "vs-dark" : "light";
  // MT-332: read-only when the caller lacks engine_room_writes.
  const readOnly = useSettingsReadOnly();

  const { data: personalization } = useQuery({
    queryKey: ["settings", "personalization"],
    queryFn: getPersonalization,
    refetchInterval: 30_000,
    staleTime: 15_000,
  });
  const files = personalization?.files ?? [];
  const statusFor = (key: PersonalizationFileKey): PersonalizationFileStatus =>
    files.find((f) => f.key === key)?.status ?? "missing";

  // Two new editors: search_queries and ats_companies. Drafts live
  // locally so the user can tweak before committing; `Save` writes
  // through /settings/commit/{key} which invalidates the pill cache.
  const [searchDraft, setSearchDraft] = useState<string>("");
  const [atsDraft, setAtsDraft] = useState<string>("");

  // Seed from live file content on mount via /settings/file/{key}.
  useEffect(() => {
    let cancel = false;
    void (async () => {
      try {
        const [sq, ats] = await Promise.all([
          getPersonalizationFile("search_queries"),
          getPersonalizationFile("ats_companies"),
        ]);
        if (cancel) return;
        setSearchDraft(sq);
        setAtsDraft(ats);
      } catch {
        // Leave both textareas blank on error.
      }
    })();
    return () => {
      cancel = true;
    };
  }, []);

  const saveSearch = useMutation({
    mutationFn: (content: string) => commitFile("search_queries", content),
    onSuccess: () => {
      toast.success("Search queries saved");
      qc.invalidateQueries({ queryKey: ["settings", "personalization"] });
    },
    onError: (err: unknown) => {
      toast.error(err instanceof ApiError ? err.detail : "Save failed");
    },
  });

  const saveAts = useMutation({
    mutationFn: (content: string) => commitFile("ats_companies", content),
    onSuccess: () => {
      toast.success("ATS companies saved");
      qc.invalidateQueries({ queryKey: ["settings", "personalization"] });
    },
    onError: (err: unknown) => {
      toast.error(err instanceof ApiError ? err.detail : "Save failed");
    },
  });

  // Monaco's uncontrolled initialization ignores later `value` changes while
  // the editor is mounting; key on readiness to force a re-mount once the
  // query resolves.
  const promptKey = `score-${promptReady ? "ready" : "loading"}`;
  const filterPromptKey = `filter-${filterPromptReady ? "ready" : "loading"}`;

  return (
    <div className="grid gap-6">
      <PersonalizationStrip />

      <Card id={`${EDITOR_ANCHOR_PREFIX}candidate_profile`}>
        <CardHeader className="flex flex-row items-center justify-between">
          <CardTitle>Candidate profile</CardTitle>
          <StatusChip status={statusFor("candidate_profile")} />
        </CardHeader>
        <CardContent>
          <ProfileForm />
        </CardContent>
      </Card>

      <Card id={`${EDITOR_ANCHOR_PREFIX}score_prompt`}>
        <CardHeader className="flex flex-row items-center justify-between">
          <CardTitle>Scoring prompt</CardTitle>
          <StatusChip status={statusFor("score_prompt")} />
        </CardHeader>
        <CardContent>
          {promptPending ? (
            <p className="text-xs text-muted-foreground">Loading…</p>
          ) : null}
          <div className="h-[400px] overflow-hidden rounded border border-border sm:h-[600px]">
            <MonacoEditor
              key={promptKey}
              language="markdown"
              value={prompt}
              onChange={(v) => setPrompt(v ?? "")}
              theme={monacoTheme}
              options={{
                wordWrap: "on",
                minimap: { enabled: false },
                readOnly,
              }}
            />
          </div>
          <button
            type="button"
            className="mt-2 inline-flex min-h-11 w-full items-center justify-center rounded bg-sky-600 px-3 py-1.5 text-sm text-white disabled:opacity-40 sm:min-h-0 sm:w-auto"
            disabled={savingPrompt || readOnly}
            title={readOnly ? READ_ONLY_TITLE : undefined}
            onClick={onSavePrompt}
          >
            {readOnly ? "View-only" : "Save prompt"}
          </button>
        </CardContent>
      </Card>

      <Card id={`${EDITOR_ANCHOR_PREFIX}filter_prompt`}>
        <CardHeader className="flex flex-row items-center justify-between">
          <CardTitle>Filter prompt</CardTitle>
          <StatusChip status={statusFor("filter_prompt")} />
        </CardHeader>
        <CardContent>
          <p className="mb-2 text-xs text-muted-foreground">
            Pre-filter noise-floor. Edits shape which JDs survive to the
            expensive scoring pass — tune this when you see garbage in the
            table.
          </p>
          {filterPromptPending ? (
            <p className="text-xs text-muted-foreground">Loading…</p>
          ) : null}
          <div className="h-[280px] overflow-hidden rounded border border-border sm:h-[400px]">
            <MonacoEditor
              key={filterPromptKey}
              language="markdown"
              value={filterPrompt}
              onChange={(v) => setFilterPrompt(v ?? "")}
              theme={monacoTheme}
              options={{
                wordWrap: "on",
                minimap: { enabled: false },
                readOnly,
              }}
            />
          </div>
          <button
            type="button"
            className="mt-2 inline-flex min-h-11 w-full items-center justify-center rounded bg-sky-600 px-3 py-1.5 text-sm text-white disabled:opacity-40 sm:min-h-0 sm:w-auto"
            disabled={savingFilterPrompt || readOnly}
            title={readOnly ? READ_ONLY_TITLE : undefined}
            onClick={onSaveFilterPrompt}
          >
            {readOnly ? "View-only" : "Save filter prompt"}
          </button>
        </CardContent>
      </Card>

      <Card id={`${EDITOR_ANCHOR_PREFIX}search_queries`}>
        <CardHeader className="flex flex-row items-center justify-between">
          <CardTitle>Search queries (TOML)</CardTitle>
          <StatusChip status={statusFor("search_queries")} />
        </CardHeader>
        <CardContent className="grid gap-3">
          <p className="text-xs text-muted-foreground">
            Controls which queries the ingest flow runs against the
            enabled sources each cycle. Saved to <code>config/search_queries.toml</code>.
          </p>
          <textarea
            value={searchDraft}
            onChange={(e) => setSearchDraft(e.target.value)}
            aria-label="Search queries TOML"
            className="min-h-[260px] rounded border border-border bg-background px-3 py-2 font-mono text-[11px]"
            spellCheck={false}
            readOnly={readOnly}
          />
          <div>
            <Button
              type="button"
              onClick={() => saveSearch.mutate(searchDraft)}
              disabled={saveSearch.isPending || readOnly}
              title={readOnly ? READ_ONLY_TITLE : undefined}
            >
              {readOnly
                ? "View-only"
                : saveSearch.isPending
                  ? "Saving…"
                  : "Save search queries"}
            </Button>
          </div>
        </CardContent>
      </Card>

      <Card id={`${EDITOR_ANCHOR_PREFIX}ats_companies`}>
        <CardHeader className="flex flex-row items-center justify-between">
          <CardTitle>ATS companies (TOML)</CardTitle>
          <StatusChip status={statusFor("ats_companies")} />
        </CardHeader>
        <CardContent className="grid gap-3">
          <p className="text-xs text-muted-foreground">
            Per-ATS list of board slugs the direct-scrape adapters hit each
            cycle. Saved to <code>config/ats_companies.toml</code>.
          </p>
          <textarea
            value={atsDraft}
            onChange={(e) => setAtsDraft(e.target.value)}
            aria-label="ATS companies TOML"
            className="min-h-[220px] rounded border border-border bg-background px-3 py-2 font-mono text-[11px]"
            spellCheck={false}
            readOnly={readOnly}
          />
          <div>
            <Button
              type="button"
              onClick={() => saveAts.mutate(atsDraft)}
              disabled={saveAts.isPending || readOnly}
              title={readOnly ? READ_ONLY_TITLE : undefined}
            >
              {readOnly
                ? "View-only"
                : saveAts.isPending
                  ? "Saving…"
                  : "Save ATS companies"}
            </Button>
          </div>
        </CardContent>
      </Card>

      <ArchetypeAdvancedRow />
      <ScoringOverridesAdvancedRow />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Archetype (advanced) — moved from the old Profile & onboarding tab.
// ---------------------------------------------------------------------------

function ArchetypeAdvancedRow() {
  const qc = useQueryClient();
  const { data: onboarding } = useQuery({
    queryKey: ["onboarding"],
    queryFn: getOnboarding,
  });
  const [archetype, setArchetype] = useState<ArchetypeSlug | "custom">(
    "custom",
  );
  useEffect(() => {
    if (onboarding) setArchetype(onboarding.archetype ?? "custom");
  }, [onboarding]);

  const saveArch = useMutation({
    mutationFn: (next: ArchetypeSlug | "custom") =>
      putOnboarding({ archetype: next === "custom" ? null : next }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["onboarding"] });
      toast.success("Archetype updated");
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Failed"),
  });

  return (
    <CollapsibleAdvanced
      title="Archetype (advanced)"
      storageKey="hireex.settings.scoring.archetype"
      defaultOpen={false}
    >
      <Card>
        <CardContent className="grid gap-3 pt-5">
          <p className="text-xs text-muted-foreground">
            The archetype picks a scoring prompt focus layer. Leave on{" "}
            <em>Custom</em> to keep the single-prompt behaviour
            (no archetype file appended).
          </p>
          <RadioGroup
            value={archetype}
            onValueChange={(v) =>
              setArchetype(v as ArchetypeSlug | "custom")
            }
            className="grid gap-2 sm:grid-cols-2"
          >
            {ARCHETYPE_OPTIONS.map((slug) => (
              <label
                key={slug}
                className={cn(
                  "flex cursor-pointer items-center gap-2 rounded border border-border px-3 py-2 text-sm",
                  archetype === slug
                    ? "border-[var(--tier-next)] bg-[var(--tier-next)]/10"
                    : "hover:bg-muted/40",
                )}
              >
                <RadioGroupItem value={slug} />
                <span>{ARCHETYPE_LABELS[slug]}</span>
              </label>
            ))}
            <label
              className={cn(
                "flex cursor-pointer items-center gap-2 rounded border border-border px-3 py-2 text-sm sm:col-span-2",
                archetype === "custom"
                  ? "border-[var(--tier-next)] bg-[var(--tier-next)]/10"
                  : "hover:bg-muted/40",
              )}
            >
              <RadioGroupItem value="custom" />
              <span>Custom — no archetype layer</span>
            </label>
          </RadioGroup>
          <div>
            <Button
              type="button"
              onClick={() => saveArch.mutate(archetype)}
              disabled={saveArch.isPending}
            >
              {saveArch.isPending ? "Saving…" : "Save archetype"}
            </Button>
          </div>
        </CardContent>
      </Card>
    </CollapsibleAdvanced>
  );
}

// ---------------------------------------------------------------------------
// Scoring overrides (advanced) — moved from the old Profile & onboarding tab.
// ---------------------------------------------------------------------------

function ScoringOverridesAdvancedRow() {
  const qc = useQueryClient();
  // MT-332: overrides write a GLOBAL repo-root file — disable when
  // the caller lacks engine_room_writes (defense-in-depth alongside
  // the MT-333 server gate).
  const readOnly = useSettingsReadOnly();
  const { data: overridesText } = useQuery({
    queryKey: ["settings", "overrides"],
    queryFn: getOverrides,
  });
  const [overridesDraft, setOverridesDraft] = useState<string>("");
  useEffect(() => {
    if (overridesText != null) setOverridesDraft(overridesText);
  }, [overridesText]);

  const saveOverridesMut = useMutation({
    mutationFn: (content: string) => saveOverrides(content),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["settings", "overrides"] });
      toast.success("Scoring overrides saved");
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Failed"),
  });

  return (
    <CollapsibleAdvanced
      title="Scoring overrides (advanced)"
      storageKey="hireex.settings.scoring.overrides"
      defaultOpen={false}
    >
      <Card>
        <CardContent className="grid gap-3 pt-5">
          <p className="text-xs text-muted-foreground">
            Appended after the archetype focus block. Rules here take
            precedence because the LLM reads them last. Keep it short —
            long overrides drown the base prompt. Saved to{" "}
            <code>prompts/user/overrides.md</code>.
          </p>
          <textarea
            value={overridesDraft}
            onChange={(e) => setOverridesDraft(e.target.value)}
            className="min-h-[200px] rounded border border-border bg-background px-3 py-2 font-mono text-[11px]"
            aria-label="Scoring overrides"
            spellCheck={false}
            placeholder={"# Example\n- Boost any job mentioning Pydantic to >= 0.70."}
            readOnly={readOnly}
          />
          <div>
            <Button
              type="button"
              onClick={() => saveOverridesMut.mutate(overridesDraft)}
              disabled={saveOverridesMut.isPending || readOnly}
              title={readOnly ? READ_ONLY_TITLE : undefined}
            >
              {readOnly
                ? "View-only"
                : saveOverridesMut.isPending
                  ? "Saving…"
                  : "Save overrides"}
            </Button>
          </div>
        </CardContent>
      </Card>
    </CollapsibleAdvanced>
  );
}

