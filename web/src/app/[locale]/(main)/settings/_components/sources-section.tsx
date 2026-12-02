"use client";

/* Sources tab for /settings: provider toggle grid + LinkedIn creds.
   No search-queries editor exists in the current draft model, so we
   omit it for now; drop it in here when a `search_queries` field lands
   on Settings.

   MT-332: read-only mode disables the toggle grid + the LinkedIn
   credential fields when the caller lacks ``engine_room_writes``. */

import { SourceToggleGrid } from "@/components/settings/source-toggle-grid";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { Settings } from "@/lib/api";

import { useSettingsReadOnly } from "./read-only-context";

const READ_ONLY_TITLE = "View-only — admins write";

export interface SourcesSectionProps {
  draft: Settings;
  setDraft: (next: Settings) => void;
  onSave: () => void;
  saving: boolean;
}

export function SourcesSection({
  draft,
  setDraft,
  onSave,
  saving,
}: SourcesSectionProps) {
  const readOnly = useSettingsReadOnly();
  return (
    <div className="grid gap-6">
      <Card>
        <CardHeader>
          <CardTitle>Providers</CardTitle>
        </CardHeader>
        <CardContent>
          <p className="mb-2 max-w-none text-xs text-muted-foreground sm:max-w-xl">
            Toggle which cited sources the agent team can read in the next
            ingest cycle. Disabled sources are skipped entirely and do not
            appear in <code>/jobs</code>.
          </p>
          <fieldset disabled={readOnly} className="contents">
            <SourceToggleGrid draft={draft} setDraft={setDraft} />
          </fieldset>
          <button
            type="button"
            className="mt-3 inline-flex min-h-11 w-full items-center justify-center rounded bg-sky-600 px-3 py-1.5 text-sm text-white disabled:opacity-40 sm:min-h-0 sm:w-auto"
            disabled={saving || readOnly}
            title={readOnly ? READ_ONLY_TITLE : undefined}
            onClick={onSave}
          >
            {readOnly ? "View-only" : "Save sources"}
          </button>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>LinkedIn credentials</CardTitle>
        </CardHeader>
        <CardContent>
          <p className="mb-2 max-w-none text-xs text-muted-foreground sm:max-w-xl">
            Required only if you ingest from LinkedIn. Credentials live in
            <code className="mx-1">config/user_settings.json</code> and override
            any <code>HIREEX_INGESTION__LINKEDIN_*</code> env var. JobSpy
            ingestion does not need these.
          </p>
          <div className="grid max-w-none gap-3 sm:max-w-xl">
            <fieldset disabled={readOnly} className="contents">
              <label className="grid gap-1">
                <span className="text-sm">Username / email</span>
                <input
                  type="email"
                  autoComplete="off"
                  className="rounded border border-border bg-background px-2 py-1 text-sm"
                  value={draft.linkedin_username ?? ""}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      linkedin_username: e.target.value || null,
                    })
                  }
                />
              </label>
              <label className="grid gap-1">
                <span className="text-sm">Password</span>
                <input
                  type="password"
                  autoComplete="off"
                  className="rounded border border-border bg-background px-2 py-1 text-sm"
                  value={draft.linkedin_password ?? ""}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      linkedin_password: e.target.value || null,
                    })
                  }
                />
              </label>
            </fieldset>
            <button
              type="button"
              className="mt-1 inline-flex min-h-11 w-full items-center justify-center rounded bg-sky-600 px-3 py-1.5 text-sm text-white disabled:opacity-40 sm:min-h-0 sm:w-auto sm:justify-self-start"
              disabled={saving || readOnly}
              title={readOnly ? READ_ONLY_TITLE : undefined}
              onClick={onSave}
            >
              {readOnly ? "View-only" : "Save LinkedIn credentials"}
            </button>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
