"use client";

/* Backend tab for /settings: OpenRouter config + model pickers.
   Parent owns the settings draft and the save mutation; we just render
   fields bound to the draft.

   T-506: `AutoProfileSection` moved out to the new "Profile & onboarding"
   tab which is now the first tab in Settings. The component itself is
   unchanged and its endpoints are back-compat (DNB invariant); we just
   stopped rendering it here too to avoid the same card appearing twice
   in the UI.

   MT-332: every input + the Save button respect ``useSettingsReadOnly``
   so a Nerd-Pack viewer cannot mutate the live config. */

import { ModelPicker } from "@/components/settings/model-picker";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { Settings } from "@/lib/api";

import { useSettingsReadOnly } from "./read-only-context";

const READ_ONLY_TITLE = "View-only — admins write";

export interface BackendSectionProps {
  draft: Settings;
  setDraft: (next: Settings) => void;
  onSave: () => void;
  saving: boolean;
}

export function BackendSection({
  draft,
  setDraft,
  onSave,
  saving,
}: BackendSectionProps) {
  const readOnly = useSettingsReadOnly();
  return (
    <div className="grid gap-6">
      <Card>
        <CardHeader>
          <CardTitle>LLM provider</CardTitle>
        </CardHeader>
        <CardContent>
          <fieldset disabled={readOnly} className="contents">
            <div className="grid max-w-none gap-3 sm:max-w-xl">
              <label className="flex items-center gap-2">
                <input type="radio" checked readOnly />
                <span>OpenRouter</span>
              </label>
              <label
                className="flex items-center gap-2 opacity-50"
                title="Not implemented in v1"
              >
                <input type="radio" disabled />
                <span>Local CLI agent</span>
                <span className="text-xs">(not implemented)</span>
              </label>
              <label
                className="flex items-center gap-2 opacity-50"
                title="Not implemented in v1"
              >
                <input type="radio" disabled />
                <span>Self-hosted CLI agent</span>
                <span className="text-xs">(not implemented)</span>
              </label>
            </div>
          </fieldset>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>OpenRouter</CardTitle>
        </CardHeader>
        <CardContent>
          <fieldset disabled={readOnly} className="contents">
            <div className="grid max-w-none gap-3 sm:max-w-xl">
              <label className="grid gap-1">
                <span className="text-sm">
                  OpenRouter API key
                  <span className="ml-1 text-xs text-muted-foreground">
                    (stored in <code>config/user_settings.json</code>; overrides env)
                  </span>
                </span>
                <input
                  type="password"
                  autoComplete="off"
                  placeholder="sk-or-v1-…"
                  className="rounded border border-border bg-background px-2 py-1 text-sm"
                  value={draft.openrouter_api_key ?? ""}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      openrouter_api_key: e.target.value || null,
                    })
                  }
                />
              </label>

              <label className="grid gap-1">
                <span className="text-sm">Base URL</span>
                <input
                  className="rounded border border-border bg-background px-2 py-1 text-sm"
                  value={draft.base_url}
                  onChange={(e) =>
                    setDraft({ ...draft, base_url: e.target.value })
                  }
                />
              </label>

              <label className="grid gap-1">
                <span className="text-sm">
                  Tavily API key
                  <span className="ml-1 text-xs text-muted-foreground">
                    (optional — enables web search, page extract, careers
                    crawl, and sitemap map for the discovery agent; agent
                    works without it)
                  </span>
                </span>
                <input
                  type="password"
                  autoComplete="off"
                  placeholder="tvly-…"
                  className="rounded border border-border bg-background px-2 py-1 text-sm"
                  value={draft.tavily_api_key ?? ""}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      tavily_api_key: e.target.value || null,
                    })
                  }
                />
              </label>
            </div>
          </fieldset>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Models</CardTitle>
        </CardHeader>
        <CardContent>
          <fieldset disabled={readOnly} className="contents">
            <div className="grid max-w-none gap-3 sm:max-w-xl">
              <ModelPicker
                label="Default model"
                value={draft.model_default}
                onChange={(v) => setDraft({ ...draft, model_default: v })}
              />
              <ModelPicker
                label="Fallback model"
                value={draft.model_fallback}
                onChange={(v) => setDraft({ ...draft, model_fallback: v })}
              />
              <ModelPicker
                label="Pre-filter model (cheap/fast; leave blank to reuse default)"
                value={draft.prefilter_model ?? ""}
                placeholder="Inherit default model"
                defaultFreeOnly
                onChange={(v) =>
                  setDraft({ ...draft, prefilter_model: v || null })
                }
              />
            </div>
          </fieldset>
        </CardContent>
      </Card>

      <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
        <button
          type="button"
          className="inline-flex min-h-11 w-full items-center justify-center rounded bg-sky-600 px-3 py-1.5 text-sm text-white disabled:opacity-40 sm:min-h-0 sm:w-auto"
          disabled={saving || readOnly}
          title={readOnly ? READ_ONLY_TITLE : undefined}
          onClick={onSave}
        >
          {readOnly ? "View-only" : "Save settings"}
        </button>
      </div>
    </div>
  );
}
