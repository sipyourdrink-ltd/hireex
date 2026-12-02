"use client";

/* Visual editor for the candidate profile that drives scoring. Five
   sections mirror the typed `CandidateProfile` shape: identity, stack,
   geo, compensation, and free-form dealbreakers. Every array field
   uses a local chip input — chips commit on Enter / comma / blur and
   a click on the × token removes one. Extra backend fields (anything
   not in the zod schema) are preserved verbatim on round-trip so we
   never silently drop data when the backend grows new keys.

   Below the form a CollapsibleAdvanced wraps a Monaco editor bound
   to the TOML export — "Load into form" imports the draft back into
   RHF via `/settings/profile/import?apply=false`. Edits to Monaco do
   NOT auto-apply; the user must press the button. */

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import dynamic from "next/dynamic";
import { useTheme } from "next-themes";
import { useEffect, useState } from "react";
import { useForm, type UseFormReturn } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { CollapsibleAdvanced } from "@/components/ui/collapsible-advanced";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  ApiError,
  type CandidateProfile,
  exportProfile,
  getProfile,
  importProfile,
  putProfile,
} from "@/lib/api";

import { ProfileDropZone } from "./profile-drop-zone";

const MonacoEditor = dynamic(() => import("@monaco-editor/react"), {
  ssr: false,
});

// ---------------------------------------------------------------------------
// Schema — mirrors CandidateProfile but every field optional so the form
// can load from a partial backend response or from an empty-file 404.
// ---------------------------------------------------------------------------
// Schema keeps input and output types aligned (no `.default()` or
// `.coerce`) so `useForm<ProfileFormValues>` plays nicely with the
// resolver type. Missing/invalid values are normalised in
// `profileToForm` before reset, not by the schema.
const profileSchema = z.object({
  identity: z.object({
    role_titles: z.array(z.string().min(1)),
    seniority: z.string(),
    years: z.number().min(0).max(60),
  }),
  stack: z.object({
    must_have: z.array(z.string().min(1)),
    nice_to_have: z.array(z.string().min(1)),
    negative: z.array(z.string().min(1)),
  }),
  geo: z.object({
    countries: z.array(z.string().min(1)),
    remote_policy: z.string(),
    timezone_band: z.string(),
    relocation: z.boolean(),
  }),
  compensation: z.object({
    min_tc_usd: z.number().min(0),
    currency: z.string(),
    equity_ok: z.boolean(),
  }),
  dealbreakers: z.array(z.string().min(1)),
});

type ProfileFormValues = z.infer<typeof profileSchema>;

const EMPTY_DEFAULTS: ProfileFormValues = {
  identity: { role_titles: [], seniority: "", years: 0 },
  stack: { must_have: [], nice_to_have: [], negative: [] },
  geo: {
    countries: [],
    remote_policy: "",
    timezone_band: "",
    relocation: false,
  },
  compensation: { min_tc_usd: 0, currency: "USD", equity_ok: true },
  dealbreakers: [],
};

/** Normalise a raw CandidateProfile into the strict form shape.
 *
 *  The visual form is a lossy projection of the real schema defined in
 *  `core/profile/schema.py`. This function maps:
 *    candidateProfile.target_roles     → identity.role_titles
 *    candidateProfile.identity         → identity.seniority  (free-text)
 *    candidateProfile.total_years      → identity.years
 *    core.tools                        → stack.must_have
 *    secondary.tools                   → stack.nice_to_have
 *    Object.keys(avoid_stack)          → stack.negative
 *    constraints.geography.primary_regions       → geo.countries
 *    constraints.preferred_work_modes[0]         → geo.remote_policy
 *    constraints.geography.neutral               → geo.timezone_band
 *    constraints.geography.acceptable_with_visa  → geo.relocation (bool)
 *    constraints.salary.floor.<currency>         → compensation.min_tc_usd
 *    first key of constraints.salary.floor       → compensation.currency
 *    preferences.reject_phrases                  → dealbreakers
 *
 *  Richer sections (`personality`, `psych_traits`, `management`, `weights`,
 *  `preferences.positive_modifiers`, `hard_no.*` flags, etc.) are not
 *  edited here but ride through `mergeFormIntoProfile` at PUT time. */
function profileToForm(p: CandidateProfile | undefined): ProfileFormValues {
  if (!p) return EMPTY_DEFAULTS;
  const cp = p.candidateProfile ?? {};
  const core = p.core ?? {};
  const secondary = p.secondary ?? {};
  const avoid = p.avoid_stack ?? {};
  const constraints = p.constraints ?? {};
  const geo = constraints.geography ?? {};
  const salary = constraints.salary ?? {};
  const prefs = p.preferences ?? {};

  // Pick the operator's "home" currency: first key in `floor`, else USD.
  const floorEntries = Object.entries(salary.floor ?? {});
  const currency = floorEntries.length > 0 ? floorEntries[0][0] : "USD";
  const minTc = salary.floor?.[currency];
  const minTcUsd = Number.isFinite(minTc as number) ? Number(minTc) : 0;

  const workModes = constraints.preferred_work_modes ?? [];
  const remotePolicy = workModes.length > 0 ? String(workModes[0]) : "";

  return {
    identity: {
      role_titles: Array.isArray(cp.target_roles) ? cp.target_roles : [],
      seniority:
        typeof cp.identity === "string" && cp.identity ? cp.identity : "",
      years: Number.isFinite(cp.total_years as number)
        ? Number(cp.total_years)
        : 0,
    },
    stack: {
      must_have: Array.isArray(core.tools) ? core.tools : [],
      nice_to_have: Array.isArray(secondary.tools) ? secondary.tools : [],
      negative: Object.keys(avoid ?? {}),
    },
    geo: {
      countries: Array.isArray(geo.primary_regions) ? geo.primary_regions : [],
      remote_policy: remotePolicy,
      timezone_band: typeof geo.neutral === "string" ? geo.neutral : "",
      relocation:
        Array.isArray(geo.acceptable_with_visa) &&
        geo.acceptable_with_visa.length > 0,
    },
    compensation: {
      min_tc_usd: minTcUsd,
      currency,
      equity_ok: true,
    },
    dealbreakers: Array.isArray(prefs.reject_phrases)
      ? prefs.reject_phrases
      : [],
  };
}

/** Merge form-owned fields back into the raw profile under the real
 *  schema sections, preserving every field the form doesn't touch
 *  (management, personality, psych_traits, weights, proof_stack,
 *  hard_no flags, preferences.positive_modifiers, etc.). Mirrors
 *  `profileToForm` in reverse. */
function mergeFormIntoProfile(
  raw: CandidateProfile | undefined,
  form: ProfileFormValues,
): CandidateProfile {
  const out: CandidateProfile = { ...(raw ?? {}) };

  // candidateProfile: target_roles, identity (free-text), total_years.
  const prevCp = (raw?.candidateProfile ?? {}) as Record<string, unknown>;
  out.candidateProfile = {
    ...prevCp,
    target_roles: form.identity.role_titles,
    identity: form.identity.seniority,
    total_years: form.identity.years,
  };

  // core.tools / secondary.tools / avoid_stack keys from form.stack.
  out.core = { ...(raw?.core ?? {}), tools: form.stack.must_have };
  out.secondary = {
    ...(raw?.secondary ?? {}),
    tools: form.stack.nice_to_have,
  };
  // Preserve existing avoid_stack reasons; add new keys with "blocked"
  // default; drop keys the user removed from the chip input.
  const prevAvoid = raw?.avoid_stack ?? {};
  const nextAvoid: Record<string, string> = {};
  for (const k of form.stack.negative) {
    nextAvoid[k] = prevAvoid[k] ?? "blocked";
  }
  out.avoid_stack = nextAvoid;

  // constraints: geography + salary + preferred_work_modes.
  const prevConstraints = raw?.constraints ?? {};
  const prevGeo = prevConstraints.geography ?? {};
  const prevSalary = prevConstraints.salary ?? {};
  const nextWorkModes = form.geo.remote_policy
    ? [form.geo.remote_policy]
    : prevConstraints.preferred_work_modes ?? [];
  // Preserve the visa list if the toggle stays true; clear it when
  // the user flips to "no relocation".
  const nextAcceptableWithVisa = form.geo.relocation
    ? prevGeo.acceptable_with_visa && prevGeo.acceptable_with_visa.length > 0
      ? prevGeo.acceptable_with_visa
      : ["global"]
    : [];
  // Rewrite floor under the chosen currency, preserving other currencies
  // and the target_min/target_max/stretch siblings.
  const nextFloor: Record<string, number> = { ...(prevSalary.floor ?? {}) };
  if (form.compensation.currency) {
    nextFloor[form.compensation.currency] = form.compensation.min_tc_usd;
  }
  out.constraints = {
    ...prevConstraints,
    preferred_work_modes: nextWorkModes,
    geography: {
      ...prevGeo,
      primary_regions: form.geo.countries,
      neutral: form.geo.timezone_band,
      acceptable_with_visa: nextAcceptableWithVisa,
    },
    salary: {
      ...prevSalary,
      floor: nextFloor,
    },
  };

  // preferences.reject_phrases hosts the free-text dealbreaker chips.
  out.preferences = {
    ...(raw?.preferences ?? {}),
    reject_phrases: form.dealbreakers,
  };

  return out;
}

export function ProfileForm() {
  const qc = useQueryClient();
  const { resolvedTheme } = useTheme();
  const monacoTheme = resolvedTheme === "dark" ? "vs-dark" : "light";

  const profileQuery = useQuery({
    queryKey: ["candidate-profile"],
    // Preserve 404 as a distinct outcome so we can render the "backend
    // not migrated yet" alert instead of a generic error toast.
    queryFn: async () => {
      try {
        return await getProfile();
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) return null;
        throw e;
      }
    },
    retry: false,
  });

  const form = useForm<ProfileFormValues>({
    resolver: zodResolver(profileSchema),
    defaultValues: EMPTY_DEFAULTS,
  });

  // Hydrate form once the query resolves (skip on 404 — the form stays
  // on its empty defaults so the user can still draft something).
  useEffect(() => {
    if (profileQuery.data) {
      form.reset(profileToForm(profileQuery.data));
    }
  }, [profileQuery.data, form]);

  const putMut = useMutation({
    mutationFn: (values: ProfileFormValues) =>
      putProfile(mergeFormIntoProfile(profileQuery.data ?? undefined, values)),
    onSuccess: (next) => {
      qc.setQueryData(["candidate-profile"], next);
      toast.success("Candidate profile saved");
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Failed to save"),
  });

  const backendMissing =
    profileQuery.isError ||
    (profileQuery.data === null && !profileQuery.isPending);

  if (profileQuery.isPending) {
    return (
      <p className="text-sm text-muted-foreground">Loading profile…</p>
    );
  }

  return (
    <div className="grid gap-6">
      {backendMissing && (
        <Alert>
          <AlertTitle>Profile backend not available</AlertTitle>
          <AlertDescription>
            <code>/settings/profile</code> returned 404. Run the backend
            migration to enable the structured candidate profile. You can
            still edit the form below and retry save — the request will
            succeed once the endpoint is live.
          </AlertDescription>
        </Alert>
      )}

      <ProfileDropZone
        onApplied={(next) => {
          qc.setQueryData(["candidate-profile"], next);
          form.reset(profileToForm(next));
        }}
      />

      <form
        onSubmit={form.handleSubmit((values) => putMut.mutate(values))}
        className="grid gap-4"
      >
        <IdentityCard form={form} />
        <StackCard form={form} />
        <GeoCard form={form} />
        <CompensationCard form={form} />
        <DealbreakersCard form={form} />

        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <Button
            type="submit"
            disabled={putMut.isPending}
            className="min-h-11 w-full sm:min-h-0 sm:w-auto"
          >
            {putMut.isPending ? "Saving…" : "Save profile"}
          </Button>
          <Button
            type="button"
            variant="ghost"
            disabled={putMut.isPending || !form.formState.isDirty}
            onClick={() => form.reset(profileToForm(profileQuery.data ?? undefined))}
            className="min-h-11 w-full sm:min-h-0 sm:w-auto"
          >
            Revert
          </Button>
        </div>
      </form>

      <CollapsibleAdvanced
        title="Raw TOML (read-only preview + load back)"
        storageKey="hireex.settings.profile.advanced"
      >
        <RawTomlPanel
          profile={mergeFormIntoProfile(
            profileQuery.data ?? undefined,
            form.getValues(),
          )}
          onLoadIntoForm={(loaded) => {
            form.reset(profileToForm(loaded));
            toast.success("Loaded TOML draft into form");
          }}
          monacoTheme={monacoTheme}
        />
      </CollapsibleAdvanced>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Chip input — commits on Enter/comma/blur, x removes. Controlled; the
// caller owns the array in RHF state via setValue.
// ---------------------------------------------------------------------------

function ChipInput({
  value,
  onChange,
  placeholder,
  ariaLabel,
}: {
  value: string[];
  onChange: (next: string[]) => void;
  placeholder?: string;
  ariaLabel: string;
}) {
  const [draft, setDraft] = useState("");

  const commit = () => {
    const trimmed = draft.trim().replace(/,$/, "");
    if (!trimmed) {
      setDraft("");
      return;
    }
    if (!value.includes(trimmed)) onChange([...value, trimmed]);
    setDraft("");
  };

  return (
    <div className="flex flex-wrap items-center gap-1.5 rounded-md border border-input bg-background px-2 py-1.5 focus-within:ring-2 focus-within:ring-ring">
      {value.map((chip) => (
        <span
          key={chip}
          className="inline-flex items-center gap-1 rounded bg-muted px-2 py-0.5 text-xs"
        >
          {chip}
          <button
            type="button"
            aria-label={`Remove ${chip}`}
            className="rounded text-muted-foreground hover:text-foreground"
            onClick={() => onChange(value.filter((v) => v !== chip))}
          >
            ×
          </button>
        </span>
      ))}
      <input
        type="text"
        aria-label={ariaLabel}
        placeholder={value.length === 0 ? placeholder : undefined}
        value={draft}
        onChange={(e) => {
          const v = e.target.value;
          if (v.endsWith(",")) {
            setDraft(v);
            commit();
          } else {
            setDraft(v);
          }
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            commit();
          } else if (
            e.key === "Backspace" &&
            draft === "" &&
            value.length > 0
          ) {
            onChange(value.slice(0, -1));
          }
        }}
        onBlur={commit}
        className="min-w-[8rem] flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground"
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Section cards — thin wrappers over RHF register/watch. Each card
// keeps its DOM local so the form stays easy to scan and re-order.
// ---------------------------------------------------------------------------

type Form = UseFormReturn<ProfileFormValues>;

function IdentityCard({ form }: { form: Form }) {
  const roleTitles = form.watch("identity.role_titles");
  return (
    <Card>
      <CardHeader>
        <CardTitle>Identity</CardTitle>
      </CardHeader>
      <CardContent className="grid gap-3">
        <div className="grid gap-1.5">
          <Label htmlFor="identity-role-titles">Role titles</Label>
          <ChipInput
            ariaLabel="Role titles"
            value={roleTitles}
            onChange={(next) =>
              form.setValue("identity.role_titles", next, {
                shouldDirty: true,
              })
            }
            placeholder="e.g. Senior ML Engineer, Staff Backend…"
          />
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="grid gap-1.5">
            <Label htmlFor="identity-seniority">Seniority</Label>
            <Input
              id="identity-seniority"
              placeholder="staff / senior / mid"
              {...form.register("identity.seniority")}
            />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="identity-years">Years of experience</Label>
            <Input
              id="identity-years"
              type="number"
              min={0}
              max={60}
              {...form.register("identity.years", { valueAsNumber: true })}
            />
          </div>
        </div>
      </CardContent>
    </Card>
  );
}

function StackCard({ form }: { form: Form }) {
  const mustHave = form.watch("stack.must_have");
  const niceToHave = form.watch("stack.nice_to_have");
  const negative = form.watch("stack.negative");
  return (
    <Card>
      <CardHeader>
        <CardTitle>Stack</CardTitle>
      </CardHeader>
      <CardContent className="grid gap-3">
        <div className="grid gap-1.5">
          <Label>Must-have</Label>
          <ChipInput
            ariaLabel="Must-have stack items"
            value={mustHave}
            onChange={(next) =>
              form.setValue("stack.must_have", next, { shouldDirty: true })
            }
            placeholder="python, pytorch, llms"
          />
        </div>
        <div className="grid gap-1.5">
          <Label>Nice-to-have</Label>
          <ChipInput
            ariaLabel="Nice-to-have stack items"
            value={niceToHave}
            onChange={(next) =>
              form.setValue("stack.nice_to_have", next, { shouldDirty: true })
            }
            placeholder="rust, ray, airflow"
          />
        </div>
        <div className="grid gap-1.5">
          <Label>Negative</Label>
          <ChipInput
            ariaLabel="Negative stack items (kill-switch)"
            value={negative}
            onChange={(next) =>
              form.setValue("stack.negative", next, { shouldDirty: true })
            }
            placeholder="php, wordpress"
          />
        </div>
      </CardContent>
    </Card>
  );
}

function GeoCard({ form }: { form: Form }) {
  const countries = form.watch("geo.countries");
  const relocation = form.watch("geo.relocation");
  return (
    <Card>
      <CardHeader>
        <CardTitle>Geo</CardTitle>
      </CardHeader>
      <CardContent className="grid gap-3">
        <div className="grid gap-1.5">
          <Label>Countries</Label>
          <ChipInput
            ariaLabel="Preferred countries"
            value={countries}
            onChange={(next) =>
              form.setValue("geo.countries", next, { shouldDirty: true })
            }
            placeholder="US, CA, UK, DE"
          />
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="grid gap-1.5">
            <Label htmlFor="geo-remote-policy">Remote policy</Label>
            <Input
              id="geo-remote-policy"
              placeholder="remote / hybrid / onsite"
              {...form.register("geo.remote_policy")}
            />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="geo-tz">Timezone band</Label>
            <Input
              id="geo-tz"
              placeholder="UTC-8…UTC+3"
              {...form.register("geo.timezone_band")}
            />
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Switch
            id="geo-relocation"
            checked={relocation}
            onCheckedChange={(v) =>
              form.setValue("geo.relocation", v, { shouldDirty: true })
            }
          />
          <Label htmlFor="geo-relocation">Open to relocation</Label>
        </div>
      </CardContent>
    </Card>
  );
}

function CompensationCard({ form }: { form: Form }) {
  const equity = form.watch("compensation.equity_ok");
  return (
    <Card>
      <CardHeader>
        <CardTitle>Compensation</CardTitle>
      </CardHeader>
      <CardContent className="grid gap-3">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="grid gap-1.5">
            <Label htmlFor="comp-min">Minimum TC (USD)</Label>
            <Input
              id="comp-min"
              type="number"
              min={0}
              step={1000}
              {...form.register("compensation.min_tc_usd", {
                valueAsNumber: true,
              })}
            />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="comp-currency">Currency</Label>
            <Input
              id="comp-currency"
              placeholder="USD"
              {...form.register("compensation.currency")}
            />
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Switch
            id="comp-equity"
            checked={equity}
            onCheckedChange={(v) =>
              form.setValue("compensation.equity_ok", v, {
                shouldDirty: true,
              })
            }
          />
          <Label htmlFor="comp-equity">Equity-heavy offers acceptable</Label>
        </div>
      </CardContent>
    </Card>
  );
}

function DealbreakersCard({ form }: { form: Form }) {
  const items = form.watch("dealbreakers");
  return (
    <Card>
      <CardHeader>
        <CardTitle>Dealbreakers</CardTitle>
      </CardHeader>
      <CardContent>
        <ChipInput
          ariaLabel="Dealbreakers"
          value={items}
          onChange={(next) =>
            form.setValue("dealbreakers", next, { shouldDirty: true })
          }
          placeholder="no-visa-sponsorship, rotating-oncall"
        />
      </CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// Raw TOML preview — fetches the server's TOML rendering of the current
// profile, lets the user edit it locally, and loads it back into the form
// via `importProfile(..., apply=false)`. The Save button in the main form
// is the only path to persistence; Monaco edits are ephemeral.
// ---------------------------------------------------------------------------

function RawTomlPanel({
  profile,
  onLoadIntoForm,
  monacoTheme,
}: {
  profile: CandidateProfile;
  onLoadIntoForm: (proposed: CandidateProfile) => void;
  monacoTheme: string;
}) {
  const qc = useQueryClient();
  const [draft, setDraft] = useState<string>("");
  const [backendMissing, setBackendMissing] = useState(false);

  const exportQuery = useQuery({
    queryKey: ["candidate-profile", "export", "toml"],
    queryFn: async () => {
      try {
        return await exportProfile("toml");
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) {
          setBackendMissing(true);
          return "";
        }
        throw e;
      }
    },
    retry: false,
  });

  useEffect(() => {
    if (exportQuery.data != null) setDraft(exportQuery.data);
  }, [exportQuery.data]);

  const loadMut = useMutation({
    mutationFn: (text: string) => importProfile(text, "toml", false),
    onSuccess: (resp) => onLoadIntoForm(resp.proposed),
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Import failed"),
  });

  const refresh = () =>
    qc.invalidateQueries({ queryKey: ["candidate-profile", "export", "toml"] });

  // Preview-only fallback when the server can't render the profile:
  // show a JSON dump so the user still sees something useful.
  const fallbackPreview = JSON.stringify(profile, null, 2);
  const key = `profile-toml-${exportQuery.data != null ? "ready" : "loading"}`;

  return (
    <div className="grid gap-2">
      {backendMissing && (
        <Alert>
          <AlertDescription>
            TOML export endpoint missing (404). Showing a JSON preview
            instead — the Load button is disabled until the backend ships.
          </AlertDescription>
        </Alert>
      )}
      <div className="h-[260px] overflow-hidden rounded border border-border sm:h-[380px]">
        <MonacoEditor
          key={key}
          language={backendMissing ? "json" : "toml"}
          value={backendMissing ? fallbackPreview : draft}
          onChange={(v) => setDraft(v ?? "")}
          theme={monacoTheme}
          options={{
            wordWrap: "on",
            minimap: { enabled: false },
            readOnly: backendMissing,
          }}
        />
      </div>
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={backendMissing || loadMut.isPending}
          onClick={() => loadMut.mutate(draft)}
        >
          {loadMut.isPending ? "Loading…" : "Load into form"}
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          disabled={backendMissing}
          onClick={refresh}
        >
          Refresh from server
        </Button>
      </div>
    </div>
  );
}
