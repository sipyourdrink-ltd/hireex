import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { JobDrawer, type JobDrawerDetails, copySummary } from "@/components/job-drawer";
import type { JobPostingDTO } from "@/lib/jobs-api";

const job: JobPostingDTO = {
  id: "synthetic-staff",
  url: "https://jobs.example.test/staff",
  attribution: "Example",
  source: "example",
  source_job_id: "staff-1",
  title: "Staff Software Engineer",
  company: "Example Co",
  location: "Remote",
  work_type: "remote",
  salary_min: null,
  salary_max: null,
  salary_currency: null,
  salary_period: null,
  keywords: [],
  description: "Full synthetic posting text used to verify progressive disclosure.",
  posted_at: "2026-12-01T00:00:00Z",
  collected_at: "2026-12-02T00:00:00Z",
  first_seen_at: "2026-12-02T00:00:00Z",
  last_seen_at: "2026-12-02T00:00:00Z",
  action: "open",
  archived: false,
  score: 64,
  duplicate: null,
};

const details: JobDrawerDetails = {
  criteria: [
    { key: "location", label: "Location", note: "Different work authorization.", met: false, score: 0, weight: 20, evidence_ids: ["e1"] },
    { key: "python", label: "Python", note: "Python is listed.", met: true, score: 25, weight: 25, evidence_ids: ["e2"] },
    { key: "leadership", label: "Leadership", note: "Leadership scope is unclear.", met: null, score: 8, weight: 20, evidence_ids: [] },
  ],
  evidence: [
    { id: "e1", label: "Posting", quote: "US work authorization is required.", section: "Requirements" },
    { id: "e2", label: "Profile", quote: "Python", section: "Skills" },
  ],
  similar: [],
  tailoring_hint: "Clarify authorization and leadership scope.",
  score: 64,
  raw_score: 70,
  freshness: 90,
};

function renderDrawer() {
  return render(
    <JobDrawer
      locale="en"
      job={job}
      details={details}
      previousJobId={null}
      nextJobId={null}
      onOpenJobChange={vi.fn()}
      onRowAction={vi.fn()}
    />,
  );
}

describe("Job drawer progressive disclosure", () => {
  it("keeps the full posting and evidence behind named tabs instead of one long wall", async () => {
    const user = userEvent.setup();
    renderDrawer();
    const drawer = await screen.findByRole("dialog");

    expect(screen.queryByText("Full synthetic posting text used to verify progressive disclosure.")).not.toBeInTheDocument();
    await user.click(within(drawer).getByRole("tab", { name: "Match" }));
    expect(await within(drawer).findByTestId("score-breakdown")).toBeInTheDocument();
    expect(within(drawer).getByText("Different work authorization.")).toBeInTheDocument();

    await user.click(within(drawer).getByRole("tab", { name: "Posting" }));
    expect(within(drawer).getByText("Full synthetic posting text used to verify progressive disclosure.")).toBeInTheDocument();
    expect(within(drawer).getByText(job.description)).toHaveClass("whitespace-pre-line");

    await user.click(within(drawer).getByRole("tab", { name: "Evidence" }));
    expect(within(drawer).getByText("US work authorization is required.")).toBeInTheDocument();
    expect(within(drawer).getByText("Python", { exact: true })).toBeInTheDocument();
  });

  it("labels model-written guidance and criteria as AI-generated, also in the copied summary", async () => {
    const user = userEvent.setup();
    renderDrawer();
    const drawer = await screen.findByRole("dialog");
    expect(within(drawer).getAllByText("AI-generated")).toHaveLength(1);
    await user.click(within(drawer).getByRole("tab", { name: "Match" }));
    await within(drawer).findByTestId("score-breakdown");
    expect(within(drawer).getByText("AI-generated")).toBeInTheDocument();
    expect(copySummary(job, details, 64)).toContain("Scores are AI-generated.");
    expect(copySummary(job, { ...details, criteria: [] }, null)).not.toContain("AI-generated");
  });

  it("keeps primary actions immediate and moves secondary statuses into one named menu", async () => {
    const user = userEvent.setup();
    renderDrawer();
    const drawer = await screen.findByRole("dialog");

    expect(within(drawer).getByRole("button", { name: "Save" })).toBeInTheDocument();
    expect(within(drawer).getByRole("button", { name: "Mark applied" })).toBeInTheDocument();
    expect(within(drawer).getByRole("button", { name: "Skip" })).toBeInTheDocument();
    expect(within(drawer).queryByRole("button", { name: "Mark open" })).not.toBeInTheDocument();

    await user.click(within(drawer).getByRole("button", { name: "More actions" }));
    const menu = await screen.findByRole("menu");
    for (const action of ["open", "interview", "offer", "rejected"]) {
      expect(menu.querySelector(`[data-job-action="${action}"]`)).not.toBeNull();
    }
  });
});
