"use client";

/* Advanced tab for /settings: semantic dedup thresholds, danger zone,
   and other power-user knobs. Every card is wrapped in
   CollapsibleAdvanced so the tab opens tidy; users expand what they
   need. The danger zone moved here from the deleted "Profile &
   onboarding" tab (T-508).

   MT-332: read-only mode disables every Save + Switch and hides the
   Danger Zone entirely (a destructive control with no preview value
   for a non-admin viewer). */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { DedupSettings } from "@/components/settings/dedup-settings";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { CollapsibleAdvanced } from "@/components/ui/collapsible-advanced";
import { Switch } from "@/components/ui/switch";
import { saveOverrides, type Settings } from "@/lib/api";

import { useSettingsReadOnly } from "./read-only-context";

const READ_ONLY_TITLE = "View-only — admins write";

export interface AdvancedSectionProps {
  draft: Settings;
  setDraft: (next: Settings) => void;
  onSave: () => void;
  saving: boolean;
}

export function AdvancedSection({
  draft,
  setDraft,
  onSave,
  saving,
}: AdvancedSectionProps) {
  const autoOn = Boolean(draft.auto_pipeline);
  const readOnly = useSettingsReadOnly();

  return (
    <div className="grid gap-4">
      <CollapsibleAdvanced
        title="Auto-pipeline"
        storageKey="hireex.settings.advanced.auto-pipeline"
        defaultOpen
      >
        <Card>
          <CardContent className="grid gap-3 pt-5">
            <div className="flex flex-col items-start gap-3 sm:flex-row sm:items-start sm:justify-between sm:gap-4">
              <div className="grid gap-1">
                <span className="text-sm font-medium">
                  Periodically auto-run ingest + score
                </span>
                <span className="text-xs text-muted-foreground">
                  When on, the API supervisor starts an <code>ingest</code>{" "}
                  cycle every 30 min and a <code>score</code> cycle every 5 min
                  (intervals overridable via <code>HIREEX_AUTO_*_INTERVAL</code>
                  ). Off means the operator explicitly clicks Start on{" "}
                  <code>/ingest</code> and <code>/score</code>. Toggles live —
                  no restart required.
                </span>
              </div>
              <Switch
                checked={autoOn}
                onCheckedChange={(checked) =>
                  setDraft({ ...draft, auto_pipeline: checked })
                }
                aria-label="Auto-pipeline toggle"
                className="shrink-0"
                disabled={readOnly}
              />
            </div>
            <button
              type="button"
              className="inline-flex min-h-11 w-full items-center justify-center rounded bg-sky-600 px-3 py-1.5 text-sm text-white disabled:opacity-40 sm:min-h-0 sm:w-fit"
              disabled={saving || readOnly}
              title={readOnly ? READ_ONLY_TITLE : undefined}
              onClick={onSave}
            >
              {readOnly ? "View-only" : "Save auto-pipeline"}
            </button>
          </CardContent>
        </Card>
      </CollapsibleAdvanced>

      <CollapsibleAdvanced
        title="Semantic dedup"
        storageKey="hireex.settings.advanced.dedup"
        defaultOpen
      >
        <Card>
          <CardContent className="pt-5">
            <fieldset disabled={readOnly} className="contents">
              <DedupSettings draft={draft} setDraft={setDraft} />
            </fieldset>
            <button
              type="button"
              className="mt-3 inline-flex min-h-11 w-full items-center justify-center rounded bg-sky-600 px-3 py-1.5 text-sm text-white disabled:opacity-40 sm:min-h-0 sm:w-auto"
              disabled={saving || readOnly}
              title={readOnly ? READ_ONLY_TITLE : undefined}
              onClick={onSave}
            >
              {readOnly ? "View-only" : "Save dedup thresholds"}
            </button>
          </CardContent>
        </Card>
      </CollapsibleAdvanced>

      {readOnly ? null : <DangerZone />}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Danger zone — moved from the deleted "Profile & onboarding" tab.
// Scoped intentionally narrow (T-508): only wipes the user overrides
// markdown. The candidate profile TOML, prompts, search queries and
// ATS companies are untouched — the user is expected to restore those
// from git history or re-run the wizard.
// ---------------------------------------------------------------------------

function DangerZone() {
  const qc = useQueryClient();
  const clearOverrides = useMutation({
    mutationFn: () => saveOverrides(""),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["settings", "overrides"] });
      qc.invalidateQueries({ queryKey: ["settings", "personalization"] });
      toast.success("Scoring overrides cleared");
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Failed"),
  });

  const onClick = () => {
    const ok = window.confirm(
      "Clear scoring overrides? The candidate profile TOML, " +
        "prompts, search queries, and ATS list are NOT touched.",
    );
    if (!ok) return;
    clearOverrides.mutate();
  };

  return (
    <CollapsibleAdvanced
      title="Danger zone"
      storageKey="hireex.settings.advanced.danger"
      defaultOpen={false}
    >
      <Card>
        <CardHeader>
          <CardTitle className="text-base">Clear scoring overrides</CardTitle>
        </CardHeader>
        <CardContent className="grid gap-3 pt-3">
          <p className="text-xs text-muted-foreground">
            Wipes <code>prompts/user/overrides.md</code> so the resolver
            drops the user-overrides layer. Nothing else is mutated.
            Restore by re-running the wizard or editing the file back.
          </p>
          <div>
            <Button
              type="button"
              variant="destructive"
              onClick={onClick}
              disabled={clearOverrides.isPending}
            >
              {clearOverrides.isPending
                ? "Clearing…"
                : "Clear scoring overrides"}
            </Button>
          </div>
        </CardContent>
      </Card>
    </CollapsibleAdvanced>
  );
}
