import React from "react";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({
  usePathname: () => "/notifications",
  useSearchParams: () => new URLSearchParams("token=test-token-12345"),
}));

import NotificationsPage from "@/app/notifications/page";
import NotificationsStoppedPage from "@/app/notifications/stopped/page";
import OperatorPage from "@/app/operator/page";
import { WorkspaceProvider } from "@/lib/workspace-context";

function renderWithWorkspace(ui: React.ReactElement) {
  return render(<WorkspaceProvider>{ui}</WorkspaceProvider>);
}

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  vi.stubGlobal(
    "fetch",
    vi.fn().mockRejectedValue(new Error("offline test environment")),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Notifications UI (Part C1, items 1-6)", () => {
  it("Items 1-3: Off by default as a normal choice; enabling reveals topics, frequency, and quiet hours", async () => {
    const user = userEvent.setup();
    renderWithWorkspace(<NotificationsPage />);

    expect(
      (await screen.findAllByText(/Silence is the default/i)).length,
    ).toBeGreaterThan(0);

    // No unread count badge on the Notifications nav item.
    const navLink = screen.getByRole("link", { name: "Notifications" });
    expect(navLink.textContent).toBe("Notifications");

    // Turn notifications on.
    await user.click(screen.getByRole("switch", { name: /Enable notifications/i }));
    expect(screen.getByText(/New postings that fit well/i)).toBeInTheDocument();
    expect(
      screen.getByText(/Background discovery needs attention/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Tracked posting no longer available/i),
    ).toBeInTheDocument();
    expect(screen.getByLabelText(/E-mail summary frequency/i)).toHaveValue(
      "never",
    );
    expect(screen.getByLabelText(/Quiet hours start/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/Quiet hours end/i)).toBeInTheDocument();
  });

  it("Item 4: In-app list newest first with paging, Open link, Mark done, and Mark all done with Undo", async () => {
    const user = userEvent.setup();
    renderWithWorkspace(<NotificationsPage />);

    expect(
      await screen.findByText(/New postings that fit your profile/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/2 more postings waiting in your list/i),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /^Mark done$/i }));
    expect(screen.getByRole("button", { name: /Undo/i })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Mark all done/i }));
    expect(
      screen.getByText(/Marked all notifications as done/i),
    ).toBeInTheDocument();
  });

  it("Item 5: One-click stop page confirms calmly without requiring sign-in", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            stopped: true,
            message:
              "Email summaries have been turned off. You can turn them back on in settings at any time.",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      ),
    );
    renderWithWorkspace(<NotificationsStoppedPage />);
    expect(
      await screen.findByText(/Email summaries have been turned off/i),
    ).toBeInTheDocument();
  });

  it("Item 6: Operator page displays outgoing mail health in one sentence with logs location", async () => {
    renderWithWorkspace(<OperatorPage />);
    expect(
      await screen.findByText(/Outgoing mail is not configured/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/docker compose logs api api-worker/i),
    ).toBeInTheDocument();
  });
});
