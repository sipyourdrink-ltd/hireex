import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...props}>
      {children}
    </a>
  ),
}));

import About, { type AboutInfo } from "@/components/about";
import copy from "@/messages/lanes/about.json";

const base: AboutInfo = {
  version: "0.7.0",
  sha: "abc1234def",
  multi_user: false,
  demo: false,
  operator: null,
  operator_missing: false,
  source_url: "https://github.com/sipyourdrink-ltd/hireex/tree/abc1234def",
  source_url_configured: false,
  privacy_url: null,
  license_name: "Hireex Job Seeker License 1.0",
  license_id: "LicenseRef-Hireex-JSL-1.0",
  required_notices: ["Required Notice: Copyright (c) 2025-2026 Alex Chernysh (https://hireex.ai)"],
  sources: [{ id: "greenhouse", label: "Greenhouse" }],
  providers: [{ id: "own_key", label: "Own key (OpenRouter)" }],
  mail_enabled: false,
};

function serve(about: AboutInfo, signedIn = false) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: unknown) => {
      const url = String(input);
      const json = (body: unknown, status = 200) =>
        new Response(JSON.stringify(body), { status });
      if (url.endsWith("/about")) return json(about);
      if (!signedIn) return json({ detail: "Authentication required" }, 401);
      if (url.endsWith("/llm/settings")) return json({ provider: "own_key", model: "vendor/model" });
      return json({ sources: { greenhouse: true, lever: false } });
    }),
  );
}

afterEach(() => vi.unstubAllGlobals());

describe("About this installation", () => {
  it("says plainly that a private local install is run by the person using it", async () => {
    serve(base, true);
    render(<About locale="en" />);
    expect(await screen.findByText(copy.en["operator.local"])).toBeInTheDocument();
    expect(screen.getByText(base.required_notices[0])).toBeInTheDocument();
    expect(screen.getByRole("link", { name: base.license_name })).toHaveAttribute(
      "href",
      "/api/about/license",
    );
    expect(screen.getByRole("link", { name: copy.en["notices.link"] })).toHaveAttribute(
      "href",
      "/api/about/notices",
    );
    expect(screen.getByRole("link", { name: base.source_url })).toHaveAttribute("href", base.source_url);
    expect(await screen.findByText("Own key (OpenRouter), vendor/model")).toBeInTheDocument();
    expect(screen.getByTestId("about-sources")).toHaveTextContent("Greenhouse");
  });

  it("shows the configured operator", async () => {
    serve({
      ...base,
      multi_user: true,
      operator: { name: "Example Club", contact: "help@example.org" },
      source_url_configured: true,
    });
    render(<About locale="en" />);
    expect(await screen.findByText("Example Club")).toBeInTheDocument();
    expect(screen.getByText("help@example.org")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByText(copy.en["source.default"])).not.toBeInTheDocument();
  });

  it("warns when a multi-user install names no operator", async () => {
    serve({ ...base, multi_user: true, operator_missing: true });
    render(<About locale="en" />);
    expect(await screen.findByRole("alert")).toHaveTextContent(copy.en["operator.missing"]);
  });

  it("does not show a person's model or sources to a signed-out visitor", async () => {
    serve({ ...base, multi_user: true });
    render(<About locale="en" />);
    await screen.findByText(base.required_notices[0]);
    expect(screen.queryByText(/vendor\/model/)).not.toBeInTheDocument();
    expect(screen.getByText(copy.en["providers.each"])).toBeInTheDocument();
  });

  it("reports a failed load", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 500 })));
    render(<About locale="en" />);
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(copy.en.error));
  });

  it("has the same keys in every language", () => {
    for (const locale of ["ru", "he"] as const) {
      expect(Object.keys(copy[locale]).sort()).toEqual(Object.keys(copy.en).sort());
    }
  });
});
