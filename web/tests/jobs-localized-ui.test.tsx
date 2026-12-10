import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ActiveFilterChips, clearAllFilterParams } from "@/components/active-filter-chips";
import { DupBadge } from "@/components/dup-badge";
import { PostedAfterPopover } from "@/components/posted-after-popover";
import { ScoreRangePopover } from "@/components/score-range-popover";
import { scoreBand, ScoreBadge } from "@/components/score-badge";
import { TierRing } from "@/components/ui/tier-ring";

describe("localized Jobs controls", () => {
  it.each([
    [0, "skip"], [34, "skip"], [49.4, "skip"], [49.5, "maybe"], [50, "maybe"],
    [59, "maybe"], [60, "maybe"], [69, "maybe"], [69.5, "next"], [70, "next"],
    [79, "next"], [80, "next"], [82, "next"], [84, "next"], [84.5, "applied"],
    [85, "applied"], [100, "applied"], [null, "unscored"], [NaN, "unscored"],
  ] as const)("matches the rounded ring for %s", (score, tier) => {
    expect(scoreBand(score)).toBe(tier);
    render(<ScoreBadge locale="ru" score={score} />);
    expect(screen.getByText(score == null || !Number.isFinite(score) ? "Без оценки" : `${Math.round(score)}%`)).toBeVisible();
  });

  it("clears company, source and page without dropping sort, direction or view", () => {
    const params = new URLSearchParams("company=Test&source=lever&page=5&q=hi&min_score=2&sort=posted&direction=asc&view=saved");
    clearAllFilterParams(params);
    expect(params.toString()).toBe("sort=posted&direction=asc&view=saved");
  });

  it.each([
    ["ru", "За всё время", "Оценка", "Минимальная оценка", "За 7 дней", "отлично", "Активные фильтры", "Сбросить всё"],
    ["he", "בכל זמן", "ציון", "ציון מינימלי", "ב־7 הימים האחרונים", "התאמה גבוהה", "מסננים פעילים", "ניקוי הכול"],
  ] as const)("keeps %s filter text, bounds and recovery actions localized", async (locale, any, score, minimum, week, tier, active, clear) => {
    const clearAll = vi.fn();
    const params = new URLSearchParams("page=7&company=Example");
    const controls = {
      filter: { company: "Example", source: "lever", action: "saved" as const, work_type: "remote" as const },
      updateParams: (change: (p: URLSearchParams) => void) => change(params),
      clearAll,
    };
    const user = userEvent.setup();
    render(<>
      <PostedAfterPopover controls={controls} locale={locale} />
      <ScoreRangePopover controls={controls} locale={locale} />
      <ActiveFilterChips controls={controls} locale={locale} />
      <TierRing locale={locale} score={90} />
      <DupBadge locale={locale} job={{ duplicate: { duplicate_of: "job-1", similarity: 0.8 } }} />
    </>);
    expect(screen.getByText(any)).toBeVisible();
    expect(screen.getByRole("img")).toHaveAccessibleName(new RegExp(tier));
    expect(screen.getByTestId("dup-badge")).not.toHaveAccessibleName(/similar to/i);
    const region = screen.getByRole("region", { name: active });
    expect(region).toHaveTextContent("Example");
    expect(region).not.toHaveTextContent(/action:|type:|saved|remote/);
    await user.click(within(region).getByRole("button", { name: clear }));
    expect(clearAll).toHaveBeenCalledOnce();
    await user.click(screen.getByText(score + " 0-100"));
    expect(await screen.findByRole("spinbutton", { name: minimum })).toBeVisible();
    await user.keyboard("{Escape}");
    await user.click(screen.getByText(any));
    await user.click(await screen.findByRole("button", { name: week }));
    expect(params.get("posted_from")).toBeTruthy();
    expect(params.has("page")).toBe(false);
    expect(params.get("company")).toBe("Example");
  });
});
