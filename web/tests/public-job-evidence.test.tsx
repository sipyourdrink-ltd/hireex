import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import { PublicJobEvidence } from "@/components/public-job-evidence";

it("shows the employer's region, the competing quote and its source", async () => {
  const date = "2026-12-10T09:00:00Z";
  render(<PublicJobEvidence locale="en" card={{
    fields: { hiring_region: "US only" }, status: "unknown", last_checked: date,
    conflicts: { hiring_region: ["US only", "Worldwide"] },
    sources: [
      { field: "hiring_region", quote: "US only", source: "https://careers.example.org/role",
        observed_at: date, kind: "employer", fresh: true },
      { field: "hiring_region", quote: "Worldwide", source: "https://board.example.org/job",
        observed_at: date, kind: "syndicated", fresh: true },
    ],
  }} />);
  await userEvent.click(screen.getByText(/Sources disagree/));
  expect(screen.getByText("Worldwide")).toBeVisible();
  expect(screen.getByRole("link", { name: "board.example.org" })).toHaveAttribute("href", "https://board.example.org/job");
});
