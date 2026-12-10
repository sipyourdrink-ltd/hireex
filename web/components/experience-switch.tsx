"use client";

/**
 * Controlled experience mode switch.
 *
 * Props:
 * - `value`: current ExperienceMode ("guided" | "standard" | "power").
 * - `onChange`: called with the newly selected mode only; no fetch / persist.
 * - `locale`: one of "en" | "ru" | "he"; labels come from the lane catalog.
 * - `disabled`: when true, no radio can be selected (defaults to false).
 * - `className`: optional styling hook.
 *
 * This primitive owns no mode side effects: it never fetches, persists, or
 * changes provider, jobs, profile, or permissions. The coordinator owns
 * wiring `value` / `onChange` to the `/api/settings` document later.
 */
import { Compass, LayoutList, SlidersHorizontal } from "lucide-react";
import { useId } from "react";

import { cn } from "cn";

import type { Locale } from "@/i18n";
import {
  EXPERIENCE_MODES,
  experienceDescription,
  experienceGroupLabel,
  experienceLabel,
  type ExperienceMode,
} from "@/lib/experience";

export type ExperienceSwitchProps = {
  value: ExperienceMode;
  onChange: (mode: ExperienceMode) => void;
  locale: Locale;
  disabled?: boolean;
  className?: string;
};

export function ExperienceSwitch({
  value,
  onChange,
  locale,
  disabled = false,
  className,
}: ExperienceSwitchProps) {
  const groupId = useId();
  const radios = EXPERIENCE_MODES.map((mode) => ({
    mode,
    id: `${groupId}-${mode}`,
    labelId: `${groupId}-${mode}-label`,
    descId: `${groupId}-${mode}-description`,
  }));

  return (
    <div
      role="radiogroup"
      aria-label={experienceGroupLabel(locale)}
      data-slot="experience-switch"
      className={cn("grid w-full grid-cols-[repeat(auto-fit,minmax(min(100%,14rem),1fr))] gap-3", className)}
    >
      {radios.map((radio) => {
        const selected = radio.mode === value;
        const Icon = { guided: Compass, standard: LayoutList, power: SlidersHorizontal }[radio.mode];
        return (
          <label
            key={radio.mode}
            htmlFor={radio.id}
            className={cn(
              "flex min-h-11 min-w-11 cursor-pointer items-start gap-3 rounded-lg border border-input px-4 py-3 text-sm transition-colors",
              "has-[:focus-visible]:border-ring has-[:focus-visible]:ring-3 has-[:focus-visible]:ring-ring/50",
              "has-checked:border-primary has-checked:bg-primary/5",
              "has-disabled:cursor-not-allowed has-disabled:opacity-50",
              className,
            )}
          >
            <input
              id={radio.id}
              type="radio"
              name={`${groupId}-experience`}
              value={radio.mode}
              checked={selected}
              disabled={disabled}
              aria-describedby={radio.descId}
              onChange={() => onChange(radio.mode)}
              className="sr-only"
            />
            <span
              aria-hidden="true"
              data-slot="experience-indicator"
              data-checked={selected ? "true" : "false"}
              className={cn(
                "mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-full border border-input",
                selected && "border-primary",
              )}
            >
              {selected ? (
                <span className="size-2 rounded-full bg-primary" />
              ) : null}
            </span>
            <span className="flex min-w-0 flex-col gap-0.5 break-words">
              <span id={radio.labelId} className="inline-flex items-center gap-1.5 font-medium">
                <Icon aria-hidden className="size-4 shrink-0" />
                {experienceLabel(radio.mode, locale)}
              </span>
              <span id={radio.descId} className="text-muted-foreground">
                {experienceDescription(radio.mode, locale)}
              </span>
            </span>
          </label>
        );
      })}
    </div>
  );
}

export type { ExperienceMode };
