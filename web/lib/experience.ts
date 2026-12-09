import type { Locale } from "@/i18n";
import laneCopy from "@/messages/lanes/experience.json";

export type ExperienceMode = "guided" | "standard" | "power";

export const EXPERIENCE_MODES: readonly ExperienceMode[] = [
  "guided",
  "standard",
  "power",
];

export const DEFAULT_EXPERIENCE_MODE: ExperienceMode = "standard";

export function isExperienceMode(value: unknown): value is ExperienceMode {
  return (
    typeof value === "string" &&
    (EXPERIENCE_MODES as readonly string[]).includes(value)
  );
}

type LaneKey = keyof (typeof laneCopy)["en"];

function tc(locale: Locale, key: LaneKey): string {
  const catalog = laneCopy[locale] as Partial<Record<LaneKey, string>>;
  const template = catalog[key];
  if (template === undefined) {
    throw new Error(`Missing translation "${key}" for locale "${locale}"`);
  }
  return template;
}

export function experienceLabel(mode: ExperienceMode, locale: Locale): string {
  return tc(locale, `experience.mode.${mode}.label`);
}

export function experienceDescription(
  mode: ExperienceMode,
  locale: Locale,
): string {
  return tc(locale, `experience.mode.${mode}.description`);
}

export function experienceGroupLabel(locale: Locale): string {
  return tc(locale, "experience.groupLabel");
}

export type GuidedStepId = "collect" | "match" | "review";

export const GUIDED_STEPS: readonly GuidedStepId[] = ["collect", "match", "review"];

export function guidedStepLabel(step: GuidedStepId, locale: Locale): string {
  return tc(locale, `experience.step.${step}`);
}

export function experienceCopy(
  locale: Locale,
  key: LaneKey,
  values: Record<string, string | number> = {},
): string {
  return tc(locale, key).replace(/\{(\w+)\}/g, (_match, name: string) =>
    String(values[name] ?? ""),
  );
}
