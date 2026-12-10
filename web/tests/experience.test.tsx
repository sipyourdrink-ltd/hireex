import * as React from "react";

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ExperienceSwitch } from "@/components/experience-switch";
import {
  DEFAULT_EXPERIENCE_MODE,
  EXPERIENCE_MODES,
  experienceDescription,
  experienceGroupLabel,
  experienceLabel,
  isExperienceMode,
  type ExperienceMode,
} from "@/lib/experience";
import laneCopy from "@/messages/lanes/experience.json";

const LOCALES = ["en", "ru", "he"] as const;

describe("experience modes", () => {
  it("test_modes_and_default_are_standard", () => {
    expect([...EXPERIENCE_MODES]).toEqual(["guided", "standard", "power"]);
    expect(DEFAULT_EXPERIENCE_MODE).toBe("standard");
    expect(isExperienceMode("guided")).toBe(true);
    expect(isExperienceMode("expert")).toBe(false);
    expect(isExperienceMode(null)).toBe(false);
  });

  it("test_every_locale_carries_every_key_without_english_fallback", () => {
    const englishKeys = Object.keys(laneCopy.en).sort();
    expect(englishKeys.length).toBeGreaterThan(0);
    for (const locale of LOCALES) {
      expect(Object.keys(laneCopy[locale]).sort()).toEqual(englishKeys);
      for (const key of englishKeys) {
        const value = laneCopy[locale][key as keyof typeof laneCopy.en];
        expect(value.trim(), `${locale}:${key}`).not.toBe("");
        if (locale !== "en") {
          expect(value, `${locale}:${key} must not reuse English`).not.toBe(
            laneCopy.en[key as keyof typeof laneCopy.en],
          );
        }
      }
    }
    for (const mode of EXPERIENCE_MODES) {
      expect(experienceLabel(mode, "en")).toBe(laneCopy.en[`experience.mode.${mode}.label`]);
      expect(experienceDescription(mode, "ru")).toMatch(/[А-Яа-яЁё]/);
      expect(experienceDescription(mode, "he")).toMatch(/[\u0590-\u05FF]/);
    }
    expect(experienceGroupLabel("en")).toBe(laneCopy.en["experience.groupLabel"]);
  });

  it("test_labels_are_neutral_and_do_not_name_audience_tiers", () => {
    for (const locale of LOCALES) {
      for (const mode of EXPERIENCE_MODES) {
        const text = `${experienceLabel(mode, locale)} ${experienceDescription(mode, locale)}`.toLowerCase();
        for (const banned of ["beginner", "novice", "newbie", "amateur", "dumb", "stupid", "simpleton"]) {
          expect(text, `${locale}:${mode}`).not.toContain(banned);
        }
      }
    }
  });

  it("test_switch_renders_three_named_radios_with_descriptions_and_44px_targets", () => {
    render(
      <ExperienceSwitch value="standard" onChange={() => {}} locale="en" />,
    );
    const group = screen.getByRole("radiogroup", { name: "Experience" });
    const radios = within(group).getAllByRole("radio");
    expect(radios).toHaveLength(3);
    expect(radios.map((radio) => radio.getAttribute("value"))).toEqual([
      "guided",
      "standard",
      "power",
    ]);
    for (const mode of EXPERIENCE_MODES) {
      const label = experienceLabel(mode, "en");
      const description = experienceDescription(mode, "en");
      const radio = within(group).getByRole("radio", { name: new RegExp(label) });
      expect(radio).toBeInTheDocument();
      expect(radio).toHaveAttribute("aria-describedby");
      expect(document.getElementById(radio.getAttribute("aria-describedby")!)?.textContent).toContain(description);
      const labelElement = radio.closest("label") as HTMLElement & { htmlFor: string };
      expect(labelElement).not.toBeNull();
      // 44 px targets: min-h-11 / min-w-11 (Tailwind 11 = 2.75rem = 44 px).
      expect(labelElement.className).toMatch(/min-h-11/);
      expect(labelElement.className).toMatch(/min-w-11/);
    }
    expect(within(group).getByRole("radio", { name: /Standard/ })).toBeChecked();
    expect(within(group).getByRole("radio", { name: /Guided/ })).not.toBeChecked();
  });

  it("test_click_and_arrow_keys_select_without_side_effects", async () => {
    const user = userEvent.setup();
    const fetchSpy = vi.fn();
    vi.stubGlobal("fetch", fetchSpy);
    const onChange = vi.fn();
    render(<ExperienceSwitch value="standard" onChange={onChange} locale="en" />);
    const group = screen.getByRole("radiogroup", { name: "Experience" });
    const radios = within(group).getAllByRole("radio");

    await user.click(within(group).getByRole("radio", { name: /Power/ }));
    expect(onChange).toHaveBeenCalledWith("power");

    // Keyboard: the checked radio is focusable, arrows fire onChange.
    radios[1]?.focus();
    await user.keyboard("{ArrowRight}");
    expect(onChange).toHaveBeenCalledWith("power");
    expect(onChange).toHaveBeenCalledTimes(2);

    // Controlled: no internal state, checked follows the prop only.
    expect(within(group).getByRole("radio", { name: /Standard/ })).toBeChecked();
    expect(onChange).toHaveBeenCalledTimes(2);
    expect(document.body.querySelectorAll("input:checked")).toHaveLength(1);
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
    vi.unstubAllGlobals();
  });

  it("test_arrow_navigation_selects_next_mode_in_a_stateful_harness", async () => {
    function Harness() {
      const [value, setValue] = React.useState<ExperienceMode>("standard");
      return <ExperienceSwitch value={value} onChange={setValue} locale="en" />;
    }
    const user = userEvent.setup();
    render(<Harness />);
    const group = screen.getByRole("radiogroup", { name: "Experience" });
    const radios = within(group).getAllByRole("radio");
    radios[1]?.focus();
    await user.keyboard("{ArrowRight}");
    expect(within(group).getByRole("radio", { name: /Power/ })).toBeChecked();
    await user.keyboard("{ArrowRight}");
    expect(within(group).getByRole("radio", { name: /Guided/ })).toBeChecked();
    await user.keyboard("{ArrowLeft}");
    expect(within(group).getByRole("radio", { name: /Power/ })).toBeChecked();
  });

  it("test_disabled_blocks_selection", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(
      <ExperienceSwitch value="standard" onChange={onChange} locale="en" disabled />,
    );
    const group = screen.getByRole("radiogroup", { name: "Experience" });
    for (const radio of within(group).getAllByRole("radio")) {
      expect(radio).toBeDisabled();
    }
    await user.click(within(group).getByRole("radio", { name: /Guided/ }));
    expect(onChange).not.toHaveBeenCalled();
  });

  it("test_switch_renders_localized_labels", () => {
    const { unmount } = render(
      <ExperienceSwitch value="guided" onChange={() => {}} locale="ru" />,
    );
    expect(screen.getByRole("radiogroup", { name: experienceGroupLabel("ru") })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: new RegExp(experienceLabel("guided", "ru")) })).toBeChecked();
    unmount();
    render(<ExperienceSwitch value="power" onChange={() => {}} locale="he" />);
    expect(screen.getByRole("radiogroup", { name: experienceGroupLabel("he") })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: new RegExp(experienceLabel("power", "he")) })).toBeChecked();
  });
});
