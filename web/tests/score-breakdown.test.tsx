/**
 * Visual Match breakdown primitive for the Job drawer.
 *
 * Contract (RED before the rewrite, GREEN after):
 * - Renders actual met / not-met / unknown counts + a ratio meter; the meter
 *   value is derived ONLY from those counts (met / total), never a fabricated
 *   per-axis score or invented weight.
 * - No criterion is dropped: >5 criteria are all available. Blockers
 *   (not met) come first in the summary; every criterion is reachable through
 *   a native <details> disclosure.
 * - Real numeric score/weight are shown only when the backend supplied them.
 * - data-testid="score-breakdown" is preserved; accessible names localized
 *   EN / RU / HE via the `locale` prop (default "en").
 */

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { ScoreBreakdown } from "@/components/score-breakdown";
import type { JobCriterion } from "@/components/job-drawer";

function criterion(
  key: string,
  label: string,
  met: boolean | null,
  note?: string,
  extra: Partial<JobCriterion> = {},
): JobCriterion {
  return { key, label, met, note: note ?? null, evidence_ids: [], ...extra };
}

/** 8 criteria: 4 met, 2 not-met (blockers), 2 unknown — >5 to defeat slicing. */
const EIGHT: JobCriterion[] = [
  criterion("role", "Role fit", true, "Senior frontend focus matches."),
  criterion("stack-a", "React depth", true, "Six years in production."),
  criterion("stack-b", "TypeScript depth", true, "Three years typed codebases."),
  criterion("ai", "AI depth", true, "Shipped an LLM feature."),
  criterion("k8s", "Kubernetes", false, "No production Kubernetes experience."),
  criterion("salary", "Salary floor", false, "Below the stated minimum."),
  criterion("growth", "Growth scope", null),
  criterion("team", "Team size", null),
];

describe("ScoreBreakdown — counts and ratio", () => {
  it("shows exact met/not-met/unknown counts for 8 criteria (no truncation)", () => {
    render(<ScoreBreakdown criteria={EIGHT} />);
    const root = screen.getByTestId("score-breakdown");
    expect(root).toHaveTextContent("4 met");
    expect(root).toHaveTextContent("2 not met");
    expect(root).toHaveTextContent("2 unknown");
    expect(root).toHaveTextContent("4 of 8 criteria met");
  });

  it("exposes an accessible meter whose value is met/total (4/8 = 0.5)", () => {
    render(<ScoreBreakdown criteria={EIGHT} />);
    const meter = screen.getByRole("meter", { name: "4 of 8 criteria met" });
    expect(meter).toHaveAttribute("aria-valuemin", "0");
    expect(meter).toHaveAttribute("aria-valuemax", "8");
    expect(meter).toHaveAttribute("aria-valuenow", "4");
    expect(meter).toHaveAttribute("aria-valuetext", "4 of 8 criteria met");
  });

  it("renders blockers first in the full disclosure, without duplicating rows", async () => {
    const user = userEvent.setup();
    render(<ScoreBreakdown criteria={EIGHT} />);
    for (const criterion of EIGHT) {
      expect(screen.getAllByText(criterion.label)).toHaveLength(1);
    }
    await user.click(screen.getByRole("button", { name: "Show all 8 criteria" }));
    for (const criterion of EIGHT) {
      expect(screen.getAllByText(criterion.label)).toHaveLength(1);
    }
    const list = screen.getByRole("list", { name: "All criteria" });
    const items = within(list).getAllByRole("listitem");
    expect(items).toHaveLength(8);
    // Blockers first: the two not-met labels precede every met label.
    const texts = items.map((item) => item.textContent ?? "");
    const firstMetIdx = texts.findIndex((t) => t.includes("Role fit"));
    expect(firstMetIdx).toBeGreaterThanOrEqual(0);
    const k8sIdx = texts.findIndex((t) => t.includes("Kubernetes"));
    const salaryIdx = texts.findIndex((t) => t.includes("Salary floor"));
    expect(k8sIdx).toBeLessThan(firstMetIdx);
    expect(salaryIdx).toBeLessThan(firstMetIdx);
  });

  it("keeps every criterion reachable via the details disclosure", async () => {
    const user = userEvent.setup();
    render(<ScoreBreakdown criteria={EIGHT} />);
    const disclosure = screen.getByRole("button", { name: "Show all 8 criteria" });
    expect(disclosure).toBeInTheDocument();
    // Before opening, details is closed: the closed content is present in the
    // DOM but not visible (native <details> hides it from the a11y tree).
    const details = screen.getByTestId("score-breakdown").querySelector("details");
    expect(details).not.toBeNull();
    expect(details).not.toHaveAttribute("open");
    await user.click(disclosure);
    const full = screen.getByRole("list", { name: "All criteria" });
    const items = within(full).getAllByRole("listitem");
    expect(items).toHaveLength(8);
    for (const label of [
      "Role fit",
      "React depth",
      "TypeScript depth",
      "AI depth",
      "Kubernetes",
      "Salary floor",
      "Growth scope",
      "Team size",
    ]) {
      expect(within(full).getByText(label)).toBeInTheDocument();
    }
    // Full label/note/status are shown inside the disclosure.
    expect(within(full).getByText("No production Kubernetes experience.")).toBeInTheDocument();
    expect(within(full).getAllByText("not met").length).toBeGreaterThanOrEqual(2);
  });
});

describe("ScoreBreakdown — no invented weights or scores", () => {
  it("shows no weight/points text when backend supplied none", () => {
    render(<ScoreBreakdown criteria={gmockEIGHT_NO_POINTS()} />);
    expect(screen.getByTestId("score-breakdown")).not.toHaveTextContent(/points/);
    expect(screen.getByTestId("score-breakdown")).not.toHaveTextContent(/of \d+ points/);
  });

  it("shows real numeric score/weight only when present", () => {
    const withPoints: JobCriterion[] = [
      criterion("role", "Role fit", true, "Strong overlap.", { score: 8, weight: 10 }),
      criterion("k8s", "Kubernetes", false, "Missing.", { score: 2, weight: 10 }),
    ];
    render(<ScoreBreakdown criteria={withPoints} />);
    const root = screen.getByTestId("score-breakdown");
    expect(root).toHaveTextContent("8 of 10 points");
    expect(root).toHaveTextContent("2 of 10 points");
    // Still honest counts, not the raw points, drive the meter.
    expect(screen.getByRole("meter", { name: "1 of 2 criteria met" })).toHaveAttribute(
      "aria-valuenow",
      "1",
    );
  });
});

function gmockEIGHT_NO_POINTS(): JobCriterion[] {
  return EIGHT.map((c) => ({ ...c, score: undefined, weight: undefined }));
}

describe("ScoreBreakdown — locales (EN/RU/HE)", () => {
  it("defaults to English", () => {
    render(<ScoreBreakdown criteria={EIGHT} />);
    expect(screen.getByRole("meter", { name: "4 of 8 criteria met" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show all 8 criteria" })).toBeInTheDocument();
  });

  it("renders Russian strings and RTL direction", () => {
    render(<ScoreBreakdown criteria={EIGHT} locale="ru" />);
    expect(screen.getByRole("meter", { name: "Выполнено критериев: 4 из 8" })).toBeInTheDocument();
    expect(screen.getByText("4 выполнено")).toBeInTheDocument();
    expect(screen.getByText("2 не выполнено")).toBeInTheDocument();
    expect(screen.getByText("2 неизвестно")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Показать все критерии (8)" }),
    ).toBeInTheDocument();
    expect(screen.getByTestId("score-breakdown")).toHaveAttribute("dir", "ltr");
  });

  it("renders Hebrew strings and RTL direction", () => {
    render(<ScoreBreakdown criteria={EIGHT} locale="he" />);
    expect(screen.getByRole("meter", { name: "4 מתוך 8 קריטריונים עומדים" })).toBeInTheDocument();
    expect(screen.getByText("4 עומדים")).toBeInTheDocument();
    expect(screen.getByText("2 לא עומדים")).toBeInTheDocument();
    expect(screen.getByText("2 לא ידועים")).toBeInTheDocument();
    expect(screen.getByTestId("score-breakdown")).toHaveAttribute("dir", "rtl");
  });

  it("gives each criterion an accessible name with label and status", async () => {
    const user = userEvent.setup();
    render(<ScoreBreakdown criteria={EIGHT} />);
    await user.click(screen.getByRole("button", { name: "Show all 8 criteria" }));
    // Labels render as their own row text; status is the sibling text node.
    const full = screen.getByRole("list", { name: "All criteria" });
    const items = within(full).getAllByRole("listitem");
    const byLabel = (label: string, status: string) =>
      items.find(
        (item) => item.textContent?.includes(label) && item.textContent?.includes(status),
      );
    expect(byLabel("Kubernetes", "not met")).toBeInTheDocument();
    expect(byLabel("Role fit", "met")).toBeInTheDocument();
    expect(byLabel("Growth scope", "unknown")).toBeInTheDocument();
  });
});

describe("ScoreBreakdown — edge cases", () => {
  it("renders nothing for empty criteria (preserved contract)", () => {
    const { container } = render(<ScoreBreakdown criteria={[]} />);
    expect(container.querySelector("[data-testid='score-breakdown']")).toBeNull();
  });

  it("handles all-unknown with 0 met without crashing", () => {
    render(<ScoreBreakdown criteria={[criterion("a", "Alpha", null), criterion("b", "Beta", null)]} />);
    const meter = screen.getByRole("meter", { name: "0 of 2 criteria met" });
    expect(meter).toHaveAttribute("aria-valuenow", "0");
    expect(meter).toHaveAttribute("aria-valuemax", "2");
  });

  it("keeps data-testid and supports keyboard focus on the disclosure", async () => {
    const user = userEvent.setup();
    render(<ScoreBreakdown criteria={EIGHT} />);
    expect(screen.getByTestId("score-breakdown")).toBeInTheDocument();
    const disclosure = screen.getByRole("button", { name: "Show all 8 criteria" });
    await user.tab();
    expect(disclosure).toHaveFocus();
  });
});
