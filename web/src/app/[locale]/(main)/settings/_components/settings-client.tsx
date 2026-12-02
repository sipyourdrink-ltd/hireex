"use client";

/* Client body for /settings. Owns the settings/prompt/profile drafts and
   the save mutations, then hands each tab just the slice of state/handlers
   it needs via the typed SettingsTabs API. Kept thin on purpose — the tab
   sections (backend/sources/scoring/advanced) render the UI.

   MT-332: when the caller lacks ``engine_room_writes`` (i.e. any Nerd
   Pack subscriber that is not also an admin), wrap the entire surface
   in a read-only context. Sections read the flag to disable inputs and
   Save buttons; the API enforces the same boundary via MT-333 so a
   curl-bypass still 403s. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import {
  getPrompt,
  getSettings,
  savePrompt,
  saveSettings,
  type Settings,
} from "@/lib/api";
import { useEntitlement } from "@/lib/entitlements";

import {
  SettingsReadOnlyBanner,
  SettingsReadOnlyProvider,
} from "./read-only-context";
import { SettingsTabs } from "./settings-tabs";

// The already-running ingest/score subprocess holds its config in memory;
// /settings POST writes the file but cannot signal running children. Make
// the "takes effect next cycle" contract loud on every save.
const NEXT_CYCLE_HINT =
  "Stop + restart the running ingest/score proc for the change to apply immediately.";

export function SettingsClient() {
  const qc = useQueryClient();
  // MT-332 + MT-335: only admins (regular or ultra) may mutate engine
  // room state. Nerd Pack subscribers see the surface but cannot save.
  const canWrite = useEntitlement("engine_room_writes");
  const readOnly = !canWrite;

  const { data: settings } = useQuery({
    queryKey: ["settings"],
    queryFn: getSettings,
  });
  const { data: promptText, isPending: promptPending } = useQuery({
    queryKey: ["prompt", "score"],
    queryFn: () => getPrompt("score"),
  });
  const { data: filterPromptText, isPending: filterPromptPending } = useQuery({
    queryKey: ["prompt", "filter"],
    queryFn: () => getPrompt("filter"),
  });
  const [draft, setDraft] = useState<Settings | null>(null);
  const [prompt, setPrompt] = useState<string>("");
  const [filterPrompt, setFilterPrompt] = useState<string>("");

  useEffect(() => {
    if (settings) setDraft(settings);
  }, [settings]);
  useEffect(() => {
    if (promptText != null) setPrompt(promptText);
  }, [promptText]);
  useEffect(() => {
    if (filterPromptText != null) setFilterPrompt(filterPromptText);
  }, [filterPromptText]);

  const saveS = useMutation({
    mutationFn: (s: Settings) => saveSettings(s),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["settings"] });
      toast.success("Settings saved", { description: NEXT_CYCLE_HINT });
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Failed"),
  });

  const saveP = useMutation({
    mutationFn: (c: string) => savePrompt(c, "score"),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["prompt", "score"] });
      toast.success("Score prompt saved", { description: NEXT_CYCLE_HINT });
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Failed"),
  });

  const saveFP = useMutation({
    mutationFn: (c: string) => savePrompt(c, "filter"),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["prompt", "filter"] });
      toast.success("Filter prompt saved", { description: NEXT_CYCLE_HINT });
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Failed"),
  });

  if (!draft) {
    return (
      <p className="text-sm text-muted-foreground">Loading settings…</p>
    );
  }

  const saveAll = () => saveS.mutate(draft);

  return (
    <SettingsReadOnlyProvider readOnly={readOnly}>
      <div className="grid gap-4">
        {readOnly ? <SettingsReadOnlyBanner /> : null}
        {!readOnly ? (
          <div className="rounded border border-amber-400/50 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-700/40 dark:bg-amber-950/40 dark:text-amber-200">
            Saved settings & prompts write to disk immediately but the
            <em className="mx-1">already-running</em>
            ingest/score process keeps its old config in memory. To apply
            a change right now, stop and restart the proc from Ingest or
            Score. Otherwise it takes effect on the next auto-cycle.
          </div>
        ) : null}

        <SettingsTabs
          backend={{
            draft,
            setDraft,
            onSave: saveAll,
            saving: saveS.isPending,
          }}
          sources={{
            draft,
            setDraft,
            onSave: saveAll,
            saving: saveS.isPending,
          }}
          scoring={{
            prompt,
            setPrompt,
            filterPrompt,
            setFilterPrompt,
            promptReady: promptText != null,
            filterPromptReady: filterPromptText != null,
            promptPending,
            filterPromptPending,
            onSavePrompt: () => saveP.mutate(prompt),
            onSaveFilterPrompt: () => saveFP.mutate(filterPrompt),
            savingPrompt: saveP.isPending,
            savingFilterPrompt: saveFP.isPending,
          }}
          advanced={{
            draft,
            setDraft,
            onSave: saveAll,
            saving: saveS.isPending,
          }}
        />
      </div>
    </SettingsReadOnlyProvider>
  );
}
