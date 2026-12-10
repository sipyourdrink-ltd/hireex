import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ProfileHelp, ProjectCredit } from "@/components/profile-help";

describe("optional help", () => {
  it.each(["en", "ru", "he"] as const)("keeps %s links opt-in and free of profile parameters", (locale) => {
    const { container } = render(<><ProfileHelp locale={locale} /><ProjectCredit locale={locale} /></>);
    const sections = container.querySelectorAll("details");
    expect(sections).toHaveLength(2);
    for (const section of sections) {
      expect(section.open).toBe(false);
      fireEvent.click(section.querySelector("summary")!);
      expect(section.open).toBe(true);
    }
    const links = screen.getAllByRole("link");
    expect(links.map((el) => el.getAttribute("href"))).toEqual([
      "https://regularcv.com/", "https://getandantino.com/?lang=" + locale, "https://bernstein.run/",
    ]);
    for (const link of links) {
      expect(link.getAttribute("target")).toBe("_blank");
      expect(link.getAttribute("rel")).toContain("noreferrer");
    }
    expect(container.querySelector("img,iframe,script")).toBeNull();
  });
});
