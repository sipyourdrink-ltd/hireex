import React from "react";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PostingFieldsPanel } from "@/components/posting-fields-panel";
import { WorkspaceProvider } from "@/lib/workspace-context";

function renderPanel() {
  return render(
    <WorkspaceProvider>
      <PostingFieldsPanel
        postingId={1001}
        postingText="Kestrel Labs hiring Senior Backend Engineer (Remote Europe, EUR 105000)."
      />
    </WorkspaceProvider>,
  );
}

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("PostingFieldsPanel (Part C2 UI)", () => {
  it("shows plain explanation and unknown fields when no model is configured", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new Error("offline test environment")),
    );
    const user = userEvent.setup();
    renderPanel();

    await user.click(screen.getByRole("button", { name: /Show fields/i }));
    expect(
      await screen.findByText(/No AI model is configured/i),
    ).toBeInTheDocument();
    expect(screen.getAllByText("Unknown").length).toBeGreaterThan(0);
  });

  it("displays verbatim evidence quotes and saves user corrections cleanly", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            posting_id: 1001,
            status: "structured",
            status_message: null,
            fields: {
              role_title: "Senior Backend Engineer",
              company_title: "Kestrel Labs",
              role_location: "Remote Europe",
              work_type: "remote",
              salary_min: 105000,
              salary_max: null,
              salary_currency: "EUR",
              keywords_extracted: ["Python"],
            },
            evidence: {
              role_title: "Senior Backend Engineer",
              salary_min: "EUR 105000",
            },
            user_overridden_fields: [],
            model_used: "llama3.2",
            tokens_used: 120,
            processed_at: "2026-12-02T19:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      ),
    );
    const user = userEvent.setup();
    renderPanel();

    await user.click(screen.getByRole("button", { name: /Show fields/i }));
    expect(
      await screen.findByText(/From text: .*EUR 105000/i),
    ).toBeInTheDocument();

    const correctButtons = screen.getAllByRole("button", { name: /^Correct$/i });
    await user.click(correctButtons[0]);
    const input = screen.getByLabelText(/New value for Role title/i);
    await user.clear(input);
    await user.type(input, "Staff Backend Engineer");
    await user.click(screen.getByRole("button", { name: /^Save$/i }));

    expect(
      await screen.findByText(/Future structuring runs will keep your value/i),
    ).toBeInTheDocument();
  });
});
