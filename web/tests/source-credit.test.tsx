import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { SourceCredit, linkRel, sourceName } from "@/components/source-credit";

describe("source credit", () => {
  it("names Remote OK and lets it see the referral", () => {
    render(<SourceCredit source="remoteok" url="https://remoteok.com/remote-jobs/1" />);
    const link = screen.getByRole("link", { name: "Remote OK" });
    expect(link.getAttribute("href")).toBe("https://remoteok.com/remote-jobs/1");
    expect(link.getAttribute("rel")).toBe("noopener");
    expect(link.getAttribute("target")).toBe("_blank");
  });

  it("links every other source to the original posting without a referrer", () => {
    render(<SourceCredit source="jobicy" url="https://jobicy.com/jobs/1-role?utm=1" />);
    const link = screen.getByRole("link", { name: "Jobicy" });
    expect(link.getAttribute("href")).toBe("https://jobicy.com/jobs/1-role?utm=1");
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
    expect(linkRel("https://jobs.lever.co/example/1")).not.toContain("nofollow");
  });

  it("names a source without a link when the URL is not a web address", () => {
    render(<SourceCredit source="greenhouse" url="javascript:alert(1)" />);
    expect(screen.getByText("Greenhouse")).toBeTruthy();
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("uses display names and keeps unknown ids as they are", () => {
    expect([sourceName("lever"), sourceName("smartrecruiters"), sourceName("custom-feed")]).toEqual([
      "Lever", "SmartRecruiters", "custom-feed",
    ]);
  });
});
