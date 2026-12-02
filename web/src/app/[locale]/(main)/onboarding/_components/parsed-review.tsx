/* MT-290 + MT-292 + MT-294 + MT-299 — parsed-review pane.
 *
 * Single-page onboarding's review surface. Shows the auto-drafted
 * profile field-by-field with an inline `[edit]` pencil, the
 * autodetected archetype as a small inline pill (no separate Direction
 * step — MT-292), and the two-question wizard (location scope + work
 * mode) inline below the summary.
 *
 * What this component is NOT:
 *   - It does NOT expose the model name, token cost, or a JSON textarea
 *     (MT-294 — those were the wizard's "Confirm" screen).
 *   - It does NOT mount per-row UpgradeAnchor tooltips on free tier
 *     (MT-299) — six of the eight rows render as read-only on free.
 *   - It does NOT include any Skip / Finish-engineering copy.
 */
"use client";

import { useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  ARCHETYPE_LABELS,
  type ArchetypeSlug,
  type CandidateProfile,
} from "@/lib/api";
import { usePlan } from "@/lib/plan";
import { cn } from "@/lib/utils";

import {
  isComplete as isWizardComplete,
  TwoQuestionWizard,
  type TwoQuestionWizardValue,
} from "./two-question-wizard";

const ARCHETYPE_OPTIONS: ArchetypeSlug[] = [
  "ai_engineer",
  "devops",
  "backend",
  "sysadmin",
  "data_engineer",
  "frontend",
];

interface SummaryRow {
  key: string;
  label: string;
  value: string;
  /** All free-plan users get to edit role + location only (MT-299). */
  freeEditable: boolean;
  /** MT-532: when ``onEdit`` is the no-op (e.g. salary_floor before the
   *  Pro paywall lands), render the row read-only across every tier so
   *  the user does not see an edit affordance whose Save button kills
   *  their input silently. */
  readOnly?: boolean;
  /** MT-532: ``"number"`` opens the numeric soft-keyboard on mobile and
   *  blocks most non-digit keystrokes at the browser layer; default
   *  is plain text. */
  inputType?: "text" | "number";
  onEdit: (next: string) => void;
}

export interface ParsedReviewProps {
  profile: CandidateProfile;
  setProfile: (next: CandidateProfile) => void;
  /** LLM-detected archetype slug. `null` = couldn't tell from résumé. */
  archetype: ArchetypeSlug | null;
  setArchetype: (next: ArchetypeSlug | null) => void;
  wizardValue: TwoQuestionWizardValue;
  setWizardValue: (next: TwoQuestionWizardValue) => void;
  /** True when user wants to start over with a different file. */
  onReset: () => void;
  /** Called when user clicks "Find me jobs". The parent owns the
   *  finalize mutation; this component is presentation + edit only. */
  onSubmit: () => void;
  /** True while finalize is in flight. */
  busy?: boolean;
  /** True when the parent rehydrated this draft from localStorage
   *  (MT-298). Surfaces a small "welcome back" banner. */
  resumed?: boolean;
}

export function ParsedReview({
  profile,
  setProfile,
  archetype,
  setArchetype,
  wizardValue,
  setWizardValue,
  onReset,
  onSubmit,
  busy = false,
  resumed = false,
}: ParsedReviewProps) {
  const { plan } = usePlan();
  const isFree = plan === "free";

  // Build a flattened summary of the rich CandidateProfile schema.
  const rows = useMemo<SummaryRow[]>(
    () => buildSummaryRows(profile, setProfile),
    [profile, setProfile],
  );

  const submitDisabled = busy || !isWizardComplete(wizardValue);

  return (
    <section className="grid gap-5">
      {resumed ? (
        <div
          role="status"
          className="rounded border border-[var(--tier-applied)]/40 bg-[var(--tier-applied)]/10 px-3 py-2 text-xs"
        >
          Welcome back — picking up where you left off.
        </div>
      ) : null}

      <header className="grid gap-1">
        <h1 className="text-2xl font-semibold tracking-tight">
          Here&apos;s what we found
        </h1>
        <p className="text-sm text-muted-foreground">
          Tweak anything that looks off, then we&apos;ll start the search.
        </p>
      </header>

      <div className="grid gap-3 rounded-lg border border-border bg-card px-4 py-3">
        <ArchetypeRow
          archetype={archetype}
          setArchetype={setArchetype}
          isFree={isFree}
        />
        {rows.map((row) => (
          <ReviewRow key={row.key} row={row} isFree={isFree} />
        ))}
        {isFree ? (
          <p className="border-t border-border pt-3 text-xs text-muted-foreground">
            Tweak more fields after your first match arrives.
          </p>
        ) : null}
      </div>

      <div className="rounded-lg border border-border bg-card px-4 py-4">
        <p className="mb-2 text-xs font-medium">
          Two quick filters for the first hunt
        </p>
        <TwoQuestionWizard value={wizardValue} onChange={setWizardValue} />
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          onClick={onReset}
          disabled={busy}
        >
          Drop a different file
        </Button>
        <Button
          type="button"
          size="lg"
          onClick={onSubmit}
          disabled={submitDisabled}
          className="min-h-[48px]"
        >
          {busy ? "Starting…" : "Find me jobs →"}
        </Button>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------
// Inline archetype pill (MT-292) — replaces the deleted Direction step.
// ---------------------------------------------------------------------------

function ArchetypeRow({
  archetype,
  setArchetype,
  isFree,
}: {
  archetype: ArchetypeSlug | null;
  setArchetype: (next: ArchetypeSlug | null) => void;
  isFree: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const detectedLabel = archetype
    ? `${ARCHETYPE_LABELS[archetype]} · auto`
    : "We'll match broadly";

  if (editing) {
    return (
      <div className="grid gap-2 border-b border-border pb-2 text-sm">
        <div className="flex items-center justify-between">
          <span className="text-muted-foreground">Direction</span>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => setEditing(false)}
          >
            Done
          </Button>
        </div>
        <div className="grid gap-1 sm:grid-cols-2">
          {ARCHETYPE_OPTIONS.map((slug) => (
            <label
              key={slug}
              className={cn(
                "flex cursor-pointer items-center gap-2 rounded border border-border px-2 py-1.5 text-xs transition-colors",
                archetype === slug
                  ? "border-[var(--tier-next)] bg-[var(--tier-next)]/10"
                  : "hover:bg-muted/40",
              )}
            >
              <input
                type="radio"
                name="archetype"
                value={slug}
                checked={archetype === slug}
                onChange={() => setArchetype(slug)}
                className="h-3 w-3"
              />
              <span>{ARCHETYPE_LABELS[slug]}</span>
            </label>
          ))}
        </div>
      </div>
    );
  }

  return (
    <div className="flex items-center justify-between gap-3 border-b border-border pb-2 text-sm">
      <span className="text-muted-foreground">Direction</span>
      <div className="flex items-center gap-2">
        <span
          className={cn(
            "rounded-full border px-2 py-0.5 text-xs",
            archetype
              ? "border-[var(--tier-applied)]/40 bg-[var(--tier-applied)]/10"
              : "border-border text-muted-foreground",
          )}
        >
          {detectedLabel}
        </span>
        {/* Free + Plus alike can correct the slug — it's not a paid
          * field. The label flips to "pick one" when detection failed
          * so the user knows they can act. */}
        {!isFree || true ? (
          <button
            type="button"
            onClick={() => setEditing(true)}
            className="text-xs text-muted-foreground underline hover:text-foreground"
          >
            {archetype ? "tweak" : "pick one"}
          </button>
        ) : null}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Per-row renderer — read-only on free, edit-pencil on plus/pro for the
// six gated rows. Role + location are always editable.
// ---------------------------------------------------------------------------

function ReviewRow({ row, isFree }: { row: SummaryRow; isFree: boolean }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(row.value);
  // MT-532: ``readOnly`` rows never show the pencil — even on Plus / Pro.
  const editable = !row.readOnly && (row.freeEditable || !isFree);

  if (editing) {
    return (
      <div className="grid gap-1 border-b border-border pb-2 text-sm last:border-b-0">
        <div className="flex items-center justify-between">
          <span className="text-muted-foreground">{row.label}</span>
          <div className="flex items-center gap-1">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => {
                setDraft(row.value);
                setEditing(false);
              }}
            >
              Cancel
            </Button>
            <Button
              type="button"
              size="sm"
              onClick={() => {
                row.onEdit(draft);
                setEditing(false);
              }}
            >
              Save
            </Button>
          </div>
        </div>
        <Input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          // MT-532: numeric inputs open the right mobile keypad and
          // block most non-digit keystrokes at the browser layer.
          {...(row.inputType === "number"
            ? { type: "number" as const, min: 0, step: 1, inputMode: "numeric" as const }
            : {})}
          autoFocus
        />
      </div>
    );
  }

  return (
    <div className="flex items-center justify-between gap-3 border-b border-border pb-2 text-sm last:border-b-0">
      <span className="text-muted-foreground">{row.label}</span>
      <div className="flex items-center gap-2">
        <span className="text-foreground">{row.value || "—"}</span>
        {editable ? (
          <button
            type="button"
            onClick={() => {
              setDraft(row.value);
              setEditing(true);
            }}
            className="text-xs text-muted-foreground underline hover:text-foreground"
          >
            edit
          </button>
        ) : null}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Profile → flat row mapping. Mirrors the schema in
// `web/src/lib/api.ts::CandidateProfile`. Only the well-known fields
// are surfaced; the rest of the rich schema rides through to the
// finalize call untouched.
// ---------------------------------------------------------------------------

function buildSummaryRows(
  profile: CandidateProfile,
  setProfile: (next: CandidateProfile) => void,
): SummaryRow[] {
  const cp = profile.candidateProfile ?? {};
  const core = profile.core ?? {};
  const constraints = profile.constraints ?? {};
  const geo = constraints.geography ?? {};
  const salary = constraints.salary ?? {};
  const targetRole = (cp.target_roles as string[] | undefined)?.[0] ?? "";
  const seniority = String(cp.identity ?? "");
  const summary = String(cp.summary ?? "");
  const totalYears =
    typeof cp.total_years === "number" ? `${cp.total_years} yrs` : "";
  const stack = ((core.tools ?? []) as string[]).slice(0, 6).join(" · ");
  const location = String(geo.preferred ?? "");
  const floor =
    salary.floor && typeof salary.floor === "object"
      ? formatSalaryFloor(salary.floor as Record<string, number>)
      : "";

  // Setters re-bake the rich profile so the finalize POST gets the
  // updated fields without losing untouched ones. The `[k: string]:
  // unknown` index sig is preserved by spread.
  const setRoleHeadline = (next: string) => {
    const nextProfile: CandidateProfile = {
      ...profile,
      candidateProfile: {
        ...(profile.candidateProfile ?? {}),
        target_roles: next ? [next] : [],
      },
    };
    setProfile(nextProfile);
  };

  const setLocation = (next: string) => {
    const nextProfile: CandidateProfile = {
      ...profile,
      constraints: {
        ...(profile.constraints ?? {}),
        geography: {
          ...(profile.constraints?.geography ?? {}),
          preferred: next,
        },
      },
    };
    setProfile(nextProfile);
  };

  const setSeniority = (next: string) => {
    setProfile({
      ...profile,
      candidateProfile: {
        ...(profile.candidateProfile ?? {}),
        identity: next,
      },
    });
  };

  const setSummary = (next: string) => {
    setProfile({
      ...profile,
      candidateProfile: {
        ...(profile.candidateProfile ?? {}),
        summary: next,
      },
    });
  };

  const setStack = (next: string) => {
    const tools = next
      .split(/[·,]/)
      .map((s) => s.trim())
      .filter(Boolean);
    setProfile({
      ...profile,
      core: { ...(profile.core ?? {}), tools },
    });
  };

  const setYears = (next: string) => {
    // MT-532: clamp to a non-negative integer. ``CandidateProfileSection.
    // total_years`` is non-Optional ``int`` with ``validate_assignment=
    // True`` server-side, so a float (``"7.5"`` → 7.5) used to 422 the
    // entire finalize. Empty / non-numeric input collapses to 0 so the
    // localStorage autosave round-trips a real value (``undefined``
    // disappears on JSON serialise and the user thinks they "lost"
    // data).
    const trimmed = next.trim();
    const parsed = trimmed === "" ? 0 : Number.parseFloat(trimmed);
    const safe = Number.isFinite(parsed)
      ? Math.max(0, Math.round(parsed))
      : 0;
    setProfile({
      ...profile,
      candidateProfile: {
        ...(profile.candidateProfile ?? {}),
        total_years: safe,
      },
    });
  };

  return [
    {
      key: "target_role",
      label: "Target role",
      value: targetRole,
      freeEditable: true,
      onEdit: setRoleHeadline,
    },
    {
      key: "location",
      label: "Location",
      value: location,
      freeEditable: true,
      onEdit: setLocation,
    },
    {
      key: "seniority",
      label: "Seniority",
      value: seniority,
      freeEditable: false,
      onEdit: setSeniority,
    },
    {
      key: "core_stack",
      label: "Core stack",
      value: stack,
      freeEditable: false,
      onEdit: setStack,
    },
    {
      key: "total_years",
      label: "Years",
      value: totalYears,
      freeEditable: false,
      inputType: "number",
      onEdit: setYears,
    },
    {
      key: "salary_floor",
      label: "Salary floor",
      value: floor,
      freeEditable: false,
      // MT-532: pencil affordance was rendering on plus/pro but the
      // Save button hit a no-op handler and the input was silently
      // dropped. Mark as read-only across every tier until the
      // editable variant lands.
      readOnly: true,
      onEdit: () => {
        /* placeholder until the salary edit flow lands. */
      },
    },
    {
      key: "summary",
      label: "Summary",
      value: summary,
      freeEditable: false,
      onEdit: setSummary,
    },
  ];
}

function formatSalaryFloor(floor: Record<string, number>): string {
  const [currency, value] = Object.entries(floor)[0] ?? [];
  if (!currency || typeof value !== "number") return "";
  const symbols: Record<string, string> = {
    USD: "$",
    EUR: "€",
    GBP: "£",
  };
  const sym = symbols[currency.toUpperCase()] ?? `${currency} `;
  return `${sym}${Math.round(value).toLocaleString()}`;
}
