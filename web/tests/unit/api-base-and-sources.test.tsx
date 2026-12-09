import React from "react";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({
  usePathname: () => "/sources",
}));

import PostingsPage from "@/app/page";
import SourcesPage from "@/app/sources/page";
import { buildApiUrl, getApiBase } from "@/lib/api-base";
import {
  fetchDiscoveryStatus,
  fetchJobs,
  fetchSettings,
  fetchSources,
} from "@/lib/api-client";
import {
  getLlmSettings,
  getLocalModelStatus,
  testLocalModelConnection,
} from "@/lib/local-model-client";
import { SAMPLE_SOURCES } from "@/lib/sample-data";
import { WorkspaceProvider } from "@/lib/workspace-context";

const ORIGINAL_API_BASE = process.env.NEXT_PUBLIC_API_BASE;

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  if (ORIGINAL_API_BASE === undefined) {
    delete process.env.NEXT_PUBLIC_API_BASE;
  } else {
    process.env.NEXT_PUBLIC_API_BASE = ORIGINAL_API_BASE;
  }
});

describe("API base configuration (NEXT_PUBLIC_API_BASE)", () => {
  it("defaults to empty string when unset or empty and keeps non-lite paths unchanged", async () => {
    delete process.env.NEXT_PUBLIC_API_BASE;
    expect(getApiBase()).toBe("");
    expect(buildApiUrl("/settings")).toBe("/settings");
    expect(buildApiUrl("/jobs")).toBe("/jobs");
    expect(buildApiUrl("/discovery/status")).toBe("/discovery/status");
    expect(buildApiUrl("/settings/llm")).toBe("/settings/llm");
    expect(buildApiUrl("/api/local-models/status")).toBe(
      "/api/local-models/status",
    );

    process.env.NEXT_PUBLIC_API_BASE = "";
    const fetcher = vi.fn().mockImplementation(async (url: string) => {
      if (url === "/jobs") {
        return new Response(JSON.stringify({ items: [], total: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ ok: true, mode: "none", models: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetcher);

    await fetchSettings();
    await fetchJobs();
    await fetchDiscoveryStatus();
    await getLlmSettings({ fetcher });
    await getLocalModelStatus({ fetcher });
    await testLocalModelConnection("http://localhost:11434", null, { fetcher });

    const calledUrls = fetcher.mock.calls.map((c) => String(c[0]));
    expect(calledUrls).toEqual([
      "/settings",
      "/jobs",
      "/discovery/status",
      "/settings/llm",
      "/api/local-models/status",
      "/api/local-models/test",
    ]);
  });

  it("prefixes routes with /api when NEXT_PUBLIC_API_BASE=/api without double-prefixing /api/local-models/*", async () => {
    process.env.NEXT_PUBLIC_API_BASE = "/api";
    expect(getApiBase()).toBe("/api");
    expect(buildApiUrl("/settings")).toBe("/api/settings");
    expect(buildApiUrl("/jobs")).toBe("/api/jobs");
    expect(buildApiUrl("/discovery/status")).toBe("/api/discovery/status");
    expect(buildApiUrl("/settings/llm")).toBe("/api/settings/llm");
    expect(buildApiUrl("/api/local-models/status")).toBe(
      "/api/local-models/status",
    );
    expect(buildApiUrl("/api/local-models/test")).toBe(
      "/api/local-models/test",
    );
    expect(buildApiUrl("/api/local-models/status", "https://host.example/api/")).toBe(
      "https://host.example/api/local-models/status",
    );

    const fetcher = vi.fn().mockImplementation(async () => {
      return new Response(
        JSON.stringify({ items: [], total: 0, ok: true, mode: "none", models: [] }),
        {
          status: 200,
          headers: { "Content-Type": "application/json" },
        },
      );
    });
    vi.stubGlobal("fetch", fetcher);

    await fetchSettings();
    await fetchJobs();
    await fetchDiscoveryStatus();
    await getLlmSettings({ fetcher });
    await getLocalModelStatus({ fetcher });
    await testLocalModelConnection("http://localhost:11434", null, { fetcher });

    const calledUrls = fetcher.mock.calls.map((c) => String(c[0]));
    expect(calledUrls).toEqual([
      "/api/settings",
      "/api/jobs",
      "/api/discovery/status",
      "/api/settings/llm",
      "/api/local-models/status",
      "/api/local-models/test",
    ]);
    for (const url of calledUrls) {
      expect(url).not.toContain("/api/api/");
    }
  });
});

describe("Sources list excludes We Work Remotely and Workable and renders backend /sources", () => {
  it("excludes wwr and workable from SAMPLE_SOURCES and backend /sources responses", async () => {
    const sampleNames = SAMPLE_SOURCES.map((s) => s.name.toLowerCase());
    const sampleLabels = SAMPLE_SOURCES.map((s) => s.label.toLowerCase());
    expect(sampleNames).not.toContain("wwr");
    expect(sampleNames).not.toContain("workable");
    expect(sampleLabels.join(" ")).not.toMatch(/we work remotely|workable/i);

    process.env.NEXT_PUBLIC_API_BASE = "/api";
    const fetcher = vi.fn().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          data: [
            { name: "remoteok", label: "Remote OK", requires_auth: false, default_on: true, enabled: true },
            { name: "wwr", label: "We Work Remotely", requires_auth: false, default_on: false, enabled: true },
            { name: "workable", label: "Workable", requires_auth: false, default_on: false, enabled: true },
            { name: "greenhouse", label: "Greenhouse", requires_auth: false, default_on: true, enabled: true },
            { name: "customboard", label: "Custom Board", requires_auth: false, default_on: false, enabled: false },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetcher);

    const res = await fetchSources();
    expect(fetcher).toHaveBeenCalledWith(
      "/api/sources",
      expect.objectContaining({ credentials: "include" }),
    );
    expect(res.is_sample).toBe(false);
    expect(res.sources.map((s) => s.name)).toEqual([
      "remoteok",
      "greenhouse",
      "customboard",
    ]);
  });

  it("renders backend sources on SourcesPage and PostingsPage without offering We Work Remotely or Workable", async () => {
    const fetcher = vi.fn().mockImplementation(async (url: string) => {
      if (url.endsWith("/sources")) {
        return new Response(
          JSON.stringify({
            data: [
              { name: "remoteok", label: "Remote OK", requires_auth: false, default_on: true, enabled: true },
              { name: "wwr", label: "We Work Remotely", requires_auth: false, default_on: false, enabled: true },
              { name: "workable", label: "Workable", requires_auth: false, default_on: false, enabled: true },
              { name: "greenhouse", label: "Greenhouse", requires_auth: false, default_on: true, enabled: true },
              { name: "ashby", label: "Ashby", requires_auth: false, default_on: false, enabled: false },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ items: [], total: 0 }), {
        status: 404,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetcher);

    const { unmount } = render(
      <WorkspaceProvider>
        <SourcesPage />
      </WorkspaceProvider>,
    );
    await waitFor(() => {
      expect(screen.getByText("Remote OK")).toBeInTheDocument();
      expect(screen.getByText("Ashby")).toBeInTheDocument();
    });
    expect(screen.queryByText(/We Work Remotely/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Workable/i)).not.toBeInTheDocument();
    unmount();

    render(
      <WorkspaceProvider>
        <PostingsPage />
      </WorkspaceProvider>,
    );
    await waitFor(() => {
      expect(screen.getByRole("option", { name: "Remote OK" })).toBeInTheDocument();
      expect(screen.getByRole("option", { name: "Ashby" })).toBeInTheDocument();
    });
    expect(screen.queryByRole("option", { name: /We Work Remotely/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("option", { name: /Workable/i })).not.toBeInTheDocument();
  });
});
