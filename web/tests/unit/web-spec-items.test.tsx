import React from "react";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({
  usePathname: () => "/",
}));

import ApplicationsPage from "@/app/applications/page";
import DataPrivacyPage from "@/app/data/page";
import DiscoveryPage from "@/app/discovery/page";
import OperatorPage from "@/app/operator/page";
import PostingsPage from "@/app/page";
import ProfilePage from "@/app/profile/page";
import SourcesPage from "@/app/sources/page";
import StatusPage from "@/app/status/page";
import WelcomePage from "@/app/welcome/page";
import { getActionLabel, getSourceAttribution } from "@/lib/api-client";
import { WorkspaceProvider } from "@/lib/workspace-context";

function renderWithWorkspace(ui: React.ReactElement) {
  return render(<WorkspaceProvider>{ui}</WorkspaceProvider>);
}

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  // Offline mock: default fetch rejects so screens exercise sample-data fallback.
  vi.stubGlobal(
    "fetch",
    vi.fn().mockRejectedValue(new Error("offline test environment")),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Hireex web interface (Spec items 1-12 & UI Rules)", () => {
  it("Item 1: Onboarding walks through 3 skippable steps and stays usable with clearly marked sample data", async () => {
    const user = userEvent.setup();
    renderWithWorkspace(<WelcomePage />);

    expect(
      screen.getByText(/Step 1 of 3: Share your CV/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/Privacy:/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Skip this step/i }));
    expect(
      screen.getByText(/Step 2 of 3: Choose where to look/i),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Skip this step/i }));
    expect(
      screen.getByText(/Step 3 of 3: Choose how to run AI/i),
    ).toBeInTheDocument();
    expect(screen.getByLabelText(/Base URL/i)).toHaveValue(
      "http://localhost:11434",
    );
    expect(
      screen.getByRole("button", { name: /Test connection/i }),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Skip this step/i }));
    expect(screen.getByText(/Setup complete/i)).toBeInTheDocument();
    expect(screen.getAllByText(/sample data/i).length).toBeGreaterThan(0);
  });

  it("Item 2: Profile renders backend CandidateProfile fields and asks nothing about health or psychology", async () => {
    const user = userEvent.setup();
    renderWithWorkspace(<ProfilePage />);

    const headline = await screen.findByLabelText(/Headline/i);
    await user.clear(headline);
    await user.type(headline, "Principal Platform Engineer");
    expect(headline).toHaveValue("Principal Platform Engineer");

    expect(
      screen.getByText(/never asks for or stores health, personality, or psychological/i),
    ).toBeInTheDocument();
    expect(screen.queryByLabelText(/personality/i)).not.toBeInTheDocument();
  });

  it("Item 3 & UI Rules §5: Sources toggles, Tavily disclosure + explicit opt-in, and no key means off", async () => {
    const user = userEvent.setup();
    renderWithWorkspace(<SourcesPage />);

    expect(screen.getByText(/Remote OK/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/How often to look/i)).toBeInTheDocument();
    expect(
      screen.getByText(/search queries go to Tavily and may be used to train its models/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Nothing from your CV, profile, or private notes is sent/i),
    ).toBeInTheDocument();
    expect(screen.queryByLabelText(/Your Tavily API key/i)).not.toBeInTheDocument();

    // Explicit opt-in reveals the user's own key input.
    await user.click(
      screen.getByRole("checkbox", {
        name: /I understand that search queries are sent to Tavily/i,
      }),
    );
    expect(screen.getByLabelText(/Your Tavily API key/i)).toBeInTheDocument();
    expect(
      screen.getByText(/Off: no API key entered/i),
    ).toBeInTheDocument();
  });

  it("Item 4 & UI Rules §5: Postings best-fit first, filters, paging, Remote OK no-nofollow, TechCrunch unchanged", async () => {
    const user = userEvent.setup();
    renderWithWorkspace(<PostingsPage />);

    expect(
      (await screen.findAllByText("Senior Python Platform Engineer")).length,
    ).toBeGreaterThan(0);
    expect(screen.getByText(/new since your last visit/i)).toBeInTheDocument();
    expect(screen.getByText(/Page 1 of/i)).toBeInTheDocument();

    // Remote OK link has no `nofollow`.
    const remoteOkLinks = screen.getAllByRole("link", { name: /Remote OK/i });
    expect(remoteOkLinks[0].getAttribute("rel") || "").not.toContain("nofollow");
    expect(remoteOkLinks[0].getAttribute("href")).toContain(
      "remoteok.example.com",
    );

    // Search filters postings cleanly.
    const searchInput = screen.getByLabelText(/Search postings/i);
    await user.type(searchInput, "Linden Forge");
    expect(
      screen.getAllByText(
        "Linden Forge raises $14M to expand local-first developer workflows",
      ).length,
    ).toBeGreaterThan(0);

    // TechCrunch attribution links to the full article with text unchanged.
    const tcAttr = getSourceAttribution(
      "techcrunch",
      "https://techcrunch.example.com/2026/12/01/linden-forge-raises-14m-local-first",
    );
    expect(tcAttr.label).toBe("TechCrunch");
    expect(tcAttr.href).toContain("techcrunch.example.com");
  });

  it("Item 5: Posting detail shows full description, collapsed fit criteria, and Disagree feedback", async () => {
    const user = userEvent.setup();
    renderWithWorkspace(<PostingsPage />);

    await screen.findAllByText("Senior Python Platform Engineer");
    expect(
      screen.getByRole("link", { name: /Apply on original site/i }),
    ).toBeInTheDocument();

    // Progressive disclosure: criteria collapsed by default.
    expect(screen.queryByText(/Role alignment/i)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Show criteria/i }));
    expect(screen.getByText(/Role alignment/i)).toBeInTheDocument();
    expect(screen.getByText(/What aligned/i)).toBeInTheDocument();

    // Disagree flow records preference feedback with Undo.
    await user.click(
      screen.getByRole("button", { name: /Disagree with this fit/i }),
    );
    await user.type(
      screen.getByLabelText(/Tell Hireex what felt off/i),
      "Too infrastructure focused",
    );
    await user.click(screen.getByRole("button", { name: /Save feedback/i }));
    expect(
      await screen.findByText(/your feedback/i),
    ).toBeInTheDocument();

    // F7-6: Saving a private note on an untracked posting must not change its status to Shortlisted.
    await user.type(
      screen.getByLabelText(/Private note/i),
      "Interesting architecture team",
    );
    await user.click(screen.getByRole("button", { name: /Save note/i }));
    expect(
      await screen.findByText(/without changing its status/i),
    ).toBeInTheDocument();
  });

  it("Item 6 & UI Rules §3: Neutral Closed label, bulk update with Undo, and Applications view", async () => {
    expect(getActionLabel("rejected")).toBe("Closed");

    const user = userEvent.setup();
    renderWithWorkspace(<PostingsPage />);
    await screen.findAllByText("Senior Python Platform Engineer");

    const boxes = screen.getAllByRole("checkbox");
    await user.click(boxes[0]);
    await user.click(boxes[1]);

    expect(screen.getByText(/2 selected/i)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Apply to selected/i }));
    expect(screen.getByText(/Updated 2 posting/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Undo/i })).toBeInTheDocument();

    cleanup();
    renderWithWorkspace(<ApplicationsPage />);
    expect(
      await screen.findByRole("tab", { name: "Closed" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("tab", { name: "Applied" }),
    ).toBeInTheDocument();
  });

  it("Item 7: Discovery screen starts, stops, configures bounds, filters history, and shows event log", async () => {
    const user = userEvent.setup();
    renderWithWorkspace(<DiscoveryPage />);

    expect(await screen.findByText(/Current agent state/i)).toBeInTheDocument();
    expect(screen.getByText(/Event log/i)).toBeInTheDocument();

    // Expand bounds configuration.
    await user.click(screen.getByRole("button", { name: /Configure bounds/i }));
    expect(screen.getByLabelText(/Time limit \(seconds\)/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/Network request limit/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/Model token limit/i)).toBeInTheDocument();

    // Start then stop discovery in sample preview mode.
    await user.click(screen.getByRole("button", { name: /Start discovery/i }));
    expect(screen.getByText(/Working right now/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Stop discovery/i }));
    expect(screen.getByText(/Idle/i)).toBeInTheDocument();
  });

  it("Item 8: Data & Privacy exports JSON, requires typed DELETE confirmation for server delete, and lists outside services", async () => {
    const user = userEvent.setup();
    renderWithWorkspace(<DataPrivacyPage />);

    expect(
      screen.getByText(/Outside services currently enabled/i),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Export all data/i }));
    await waitFor(() =>
      expect(screen.getByLabelText(/Export preview/i)).toBeInTheDocument(),
    );

    // Delete button stays disabled until user types DELETE.
    const delBtn = screen.getByRole("button", { name: /Delete all my data/i });
    expect(delBtn).toBeDisabled();
    await user.type(
      screen.getByLabelText(/Type DELETE to confirm/i),
      "DELETE",
    );
    expect(delBtn).toBeEnabled();
    await user.click(delBtn);
    expect(
      await screen.findByText(/cleared local browser data|have been deleted/i),
    ).toBeInTheDocument();
  });

  it("Item 9: Comfort controls — theme toggle, density switch, hide fit scores, and skip link", async () => {
    const user = userEvent.setup();
    renderWithWorkspace(<PostingsPage />);
    await screen.findAllByText("Senior Python Platform Engineer");

    expect(screen.getByText("Skip to main content")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Hide fit scores/i }));
    expect(screen.queryByText(/^Fit \d+$/)).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Switch density/i }));
    expect(document.documentElement.getAttribute("data-density")).toBe("compact");

    await user.click(screen.getByRole("button", { name: /Switch to dark theme/i }));
    expect(document.documentElement.classList.contains("dark")).toBe(true);
  });

  it("Item 10: Install confirmation page confirms Hireex is running and explains next steps", async () => {
    renderWithWorkspace(<StatusPage />);
    expect(screen.getByText(/Hireex is running/i)).toBeInTheDocument();
    expect(screen.getByText(/What to do next/i)).toBeInTheDocument();
  });

  it("Items 11 & 12: Operator console manages invites, states isolation, and shows one-sentence discovery health with logs", async () => {
    const user = userEvent.setup();
    renderWithWorkspace(<OperatorPage />);

    expect(
      await screen.findByText(/Background discovery is healthy/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/docker compose logs api-worker/i)).toBeInTheDocument();
    expect(
      screen.getByText(/every user sees only their own profile/i),
    ).toBeInTheDocument();

    await user.type(
      screen.getByLabelText(/Invite user by email/i),
      "teammate@example.com",
    );
    await user.click(screen.getByRole("button", { name: /Invite user/i }));
    expect(await screen.findByText("teammate@example.com")).toBeInTheDocument();
  });
});
