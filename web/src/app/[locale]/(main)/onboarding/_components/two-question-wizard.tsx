/* MT-06 / MT-975 — the constrained two-question wizard.
 *
 * Two questions, two distinct axes:
 *   1. Where should we look? (city / country / continent / worldwide /
 *      selected_countries) — geographic scope ONLY.
 *   2. What kind of work? (remote / hybrid / onsite) — multi-select; an
 *      empty selection is treated as "any" by the parent on submit.
 *
 * MT-975: pre-this commit "Remote" appeared as a scope option AND as a
 * work-mode option, which collapsed two distinct axes into one and
 * confused users. The scope axis is now geography-only; the work-mode
 * axis is a checkbox group so a user can pick e.g. Remote + Hybrid at
 * the same time. "Any" is implicit (zero selected).
 *
 * MT-290 — relocated from `wizard/_components/` when the 5-step wizard
 * was deleted in favour of the single-page surface.
 */
"use client";

import { useTranslations } from "next-intl";

import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import {
  RadioGroup,
  RadioGroupItem,
} from "@/components/ui/radio-group";
import type { LocationScope, WorkMode } from "@/lib/api";

/** Scope options surfaced to the user. The ``LocationScope`` type still
 *  carries ``"remote"`` for backwards-compat with any persisted draft, but
 *  the wizard no longer offers it as a pickable option (MT-975 — the
 *  remote-vs-onsite axis lives in question 2 now). */
const SCOPE_OPTIONS: { value: Exclude<LocationScope, "remote">; key: string }[] = [
  { value: "city", key: "scope_city" },
  { value: "country", key: "scope_country" },
  { value: "continent", key: "scope_continent" },
  { value: "worldwide", key: "scope_worldwide" },
  { value: "selected_countries", key: "scope_selected_countries" },
];

/** Concrete work-mode picks. ``"any"`` is the implicit fallback when zero
 *  boxes are checked, so it is intentionally NOT a checkbox option — that
 *  would let the user select "Any + Remote" which is meaningless. */
const WORK_MODE_OPTIONS: { value: Exclude<WorkMode, "any">; key: string }[] = [
  { value: "remote", key: "work_remote" },
  { value: "hybrid", key: "work_hybrid" },
  { value: "onsite", key: "work_onsite" },
];

export interface TwoQuestionWizardValue {
  locationScope: LocationScope | null;
  /** Free-form text the user types in the picker; comma-split before submit. */
  locationTargetsRaw: string;
  /** MT-975: multi-select. Empty array = "any" (no work-mode constraint). */
  workModes: WorkMode[];
}

export const EMPTY_WIZARD_VALUE: TwoQuestionWizardValue = {
  locationScope: null,
  locationTargetsRaw: "",
  workModes: [],
};

export function isComplete(v: TwoQuestionWizardValue): boolean {
  // MT-975: ``workModes`` may be empty (= "any"); only the scope axis
  // is required to commit.
  if (!v.locationScope) return false;
  if (
    v.locationScope === "selected_countries" &&
    v.locationTargetsRaw.trim().length === 0
  ) {
    return false;
  }
  return true;
}

export function splitTargets(raw: string): string[] {
  return raw
    .split(",")
    .map((s) => s.trim())
    .filter((s) => s.length > 0);
}

/** MT-975: derive the singular ``work_mode`` the legacy backend route
 *  still expects. ``[]`` and any non-singleton selection collapse to
 *  ``"any"`` — never a narrowing pick — so a user who checked Remote +
 *  Hybrid does not silently get filtered to one of the two server-side. */
export function deriveLegacyWorkMode(modes: WorkMode[]): WorkMode {
  if (modes.length === 1) return modes[0]!;
  return "any";
}

export interface TwoQuestionWizardProps {
  value: TwoQuestionWizardValue;
  onChange: (next: TwoQuestionWizardValue) => void;
}

export function TwoQuestionWizard({
  value,
  onChange,
}: TwoQuestionWizardProps) {
  const t = useTranslations("app.onboarding.wizard");
  const toggleMode = (mode: Exclude<WorkMode, "any">, checked: boolean) => {
    const next = checked
      ? Array.from(new Set<WorkMode>([...value.workModes, mode]))
      : value.workModes.filter((m) => m !== mode);
    onChange({ ...value, workModes: next });
  };
  return (
    <div className="hx-two-q-wizard space-y-6" data-testid="two-question-wizard">
      <fieldset>
        <legend className="text-sm font-semibold">{t("scope_legend")}</legend>
        <RadioGroup
          className="mt-2"
          value={value.locationScope ?? ""}
          onValueChange={(v) =>
            onChange({ ...value, locationScope: v as LocationScope })
          }
        >
          {SCOPE_OPTIONS.map((opt) => (
            <label
              key={opt.value}
              className="flex items-center gap-2 text-sm"
            >
              <RadioGroupItem value={opt.value} />
              {t(opt.key)}
            </label>
          ))}
        </RadioGroup>
        {value.locationScope === "selected_countries" && (
          <Input
            data-testid="location-targets-input"
            className="mt-2"
            placeholder={t("targets_placeholder")}
            value={value.locationTargetsRaw}
            onChange={(e) =>
              onChange({ ...value, locationTargetsRaw: e.target.value })
            }
          />
        )}
      </fieldset>
      <fieldset>
        <legend className="text-sm font-semibold">{t("work_legend")}</legend>
        <p className="mt-1 text-xs text-muted-foreground">{t("work_hint")}</p>
        <div className="mt-2 grid gap-1.5" data-testid="work-modes-group">
          {WORK_MODE_OPTIONS.map((opt) => {
            const checked = value.workModes.includes(opt.value);
            return (
              <label
                key={opt.value}
                className="flex items-center gap-2 text-sm"
              >
                <Checkbox
                  data-testid={`work-mode-${opt.value}`}
                  checked={checked}
                  onCheckedChange={(c) => toggleMode(opt.value, c)}
                />
                {t(opt.key)}
              </label>
            );
          })}
        </div>
      </fieldset>
    </div>
  );
}
