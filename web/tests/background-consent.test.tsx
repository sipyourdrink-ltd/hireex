import { createElement } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

const routerMock = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
vi.mock("next/navigation", () => ({ usePathname: () => "/", useRouter: () => routerMock }));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) =>
    createElement("a", { href, ...props }, children),
}));

import { PrivacyPage } from "@/components/privacy";
import { ExperienceProvider } from "@/lib/use-experience";
import laneCopy from "@/messages/lanes/account.json";

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

function install(model: string) {
  const puts: unknown[] = [];
  const settings = { provider: "own_key", model, background_consent: false };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (!String(input).endsWith("/llm/settings")) return json({}, 404);
      if (init?.method === "PUT") {
        const patch = JSON.parse(String(init.body));
        puts.push(patch);
        return json({ ...settings, ...patch });
      }
      return json(settings);
    }),
  );
  return puts;
}

const page = () =>
  render(createElement(ExperienceProvider, null, createElement(PrivacyPage, { locale: "en" })));

afterEach(() => vi.unstubAllGlobals());

describe("background scoring consent", () => {
  it("warns about free providers and stores an explicit yes", async () => {
    const puts = install("vendor/model:free");
    page();

    const box = await screen.findByRole("checkbox", { name: /vendor\/model:free/ });
    expect(screen.getByText(laneCopy.en["privacy.backgroundWarning"])).toBeTruthy();
    expect(box.getAttribute("aria-checked")).toBe("false");

    await userEvent.click(box);

    await waitFor(() => expect(box.getAttribute("aria-checked")).toBe("true"));
    expect(puts).toEqual([{ background_consent: true }]);
  });

  it("asks nothing for a model that is never sent to in the background", async () => {
    install("vendor/paid-model");
    page();

    await screen.findByTestId("privacy-page");
    expect(screen.queryByTestId("privacy-background")).toBeNull();
  });
});
