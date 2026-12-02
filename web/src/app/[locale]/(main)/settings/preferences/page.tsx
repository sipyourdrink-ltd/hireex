"use client";

/* Batch W (MT-930 / MT-932 / MT-963) — user-side scorer knobs.
 *
 * Standalone page so regular users (no Nerd Pack add-on) can still
 * tune their score floor, role archetype, and geo buckets without
 * tripping the engineering-surface gate that wraps /settings.
 * Three chip components compose into a single "Save" round-trip; the
 * /score list invalidates on success so the user immediately sees
 * the re-ranked feed.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  getMyPreferences,
  getPreferenceCatalogues,
  saveMyPreferences,
  type UserPreferences,
} from "@/lib/api";

import { GeoPreferenceChips } from "../_components/geo-preference-chips";
import { MinScoreSlider } from "../_components/min-score-slider";
import { RolePreferenceChips } from "../_components/role-preference-chips";

const EMPTY_DRAFT: UserPreferences = {
  min_unified_score: null,
  role_preferences: null,
  geo_preferences: null,
};

export default function PreferencesPage() {
  const qc = useQueryClient();
  const t = useTranslations("app.preferences.page");

  const { data: persisted } = useQuery({
    queryKey: ["me", "preferences"],
    queryFn: getMyPreferences,
  });
  const { data: catalogues } = useQuery({
    queryKey: ["me", "preferences", "catalogue"],
    queryFn: getPreferenceCatalogues,
    staleTime: 5 * 60_000,
  });

  const [draft, setDraft] = useState<UserPreferences>(EMPTY_DRAFT);
  useEffect(() => {
    if (persisted) setDraft(persisted);
  }, [persisted]);

  const save = useMutation({
    mutationFn: (next: UserPreferences) => saveMyPreferences(next),
    onSuccess: (saved) => {
      setDraft(saved);
      qc.invalidateQueries({ queryKey: ["me", "preferences"] });
      qc.invalidateQueries({ queryKey: ["jobs"] });
      qc.invalidateQueries({ queryKey: ["jobs", "stats"] });
      toast.success(t("saved"));
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : t("save_failed")),
  });

  const isPending = save.isPending;
  const roles = catalogues?.roles ?? [];
  const buckets = catalogues?.geo_buckets ?? [];
  const rolePref = draft.role_preferences ?? { prefer: [], avoid: [] };
  const geoPref = draft.geo_preferences ?? { buckets: [], country: null };

  return (
    <main className="mx-auto flex max-w-2xl flex-col gap-4 px-4 py-6 sm:px-6">
      <header className="grid gap-1">
        <h1 className="text-lg font-semibold tracking-tight">
          {t("title")}
        </h1>
        <p className="text-sm text-muted-foreground">{t("subtitle")}</p>
      </header>

      <MinScoreSlider
        value={draft.min_unified_score}
        onChange={(next) =>
          setDraft((d) => ({ ...d, min_unified_score: next }))
        }
        disabled={isPending}
      />

      <RolePreferenceChips
        catalogue={roles}
        prefer={rolePref.prefer}
        avoid={rolePref.avoid}
        onChange={(next) =>
          setDraft((d) => ({
            ...d,
            role_preferences:
              next.prefer.length === 0 && next.avoid.length === 0 ? null : next,
          }))
        }
        disabled={isPending}
      />

      <GeoPreferenceChips
        buckets={buckets}
        selected={geoPref.buckets}
        country={geoPref.country ?? null}
        onChange={(next) =>
          setDraft((d) => ({
            ...d,
            geo_preferences:
              next.buckets.length === 0 && !next.country ? null : next,
          }))
        }
        disabled={isPending}
      />

      <div className="flex items-center justify-end gap-2">
        <Button
          variant="ghost"
          onClick={() => persisted && setDraft(persisted)}
          disabled={isPending}
        >
          {t("revert")}
        </Button>
        <Button onClick={() => save.mutate(draft)} disabled={isPending}>
          {isPending ? t("saving") : t("save")}
        </Button>
      </div>
    </main>
  );
}
