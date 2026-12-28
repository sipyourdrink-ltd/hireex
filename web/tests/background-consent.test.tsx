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

const updatedAt = "2026-12-26T12:00:00.123456Z";

function install(model: string, changedModel?: string) {
  const puts: unknown[] = [];
  let settings = { provider: "own_key", model, updated_at: updatedAt, background_consent: false };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (!String(input).endsWith("/llm/settings")) return json({}, 404);
      if (init?.method === "PUT") {
        const patch = JSON.parse(String(init.body));
        puts.push(patch);
        if (changedModel && puts.length === 1) {
          settings = { ...settings, model: changedModel, updated_at: "2026-12-26T12:01:00Z" };
          return json({}, 409);
        }
        settings = { ...settings, background_consent: patch.background_consent };
        return json(settings);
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
    expect(puts).toEqual([
      {
        background_consent: true,
        background_consent_for: { provider: "own_key", model: "vendor/model:free", updated_at: updatedAt },
      },
    ]);

    await userEvent.click(box);
    await waitFor(() => expect(box.getAttribute("aria-checked")).toBe("false"));
    expect(puts[1]).toEqual({ background_consent: false });
  });

  it("refreshes the destination after a conflict and waits for a new choice", async () => {
    const puts = install("vendor/first:free", "vendor/second:free");
    page();
    await userEvent.click(await screen.findByRole("checkbox", { name: /vendor\/first:free/ }));

    const current = await screen.findByRole("checkbox", { name: /vendor\/second:free/ });
    expect(current.getAttribute("aria-checked")).toBe("false");
    expect(screen.getByText(laneCopy.en["privacy.backgroundChanged"])).toBeTruthy();
    expect(puts).toHaveLength(1);

    await userEvent.click(current);
    await waitFor(() => expect(current.getAttribute("aria-checked")).toBe("true"));
    expect(puts[1]).toEqual({
      background_consent: true,
      background_consent_for: {
        provider: "own_key",
        model: "vendor/second:free",
        updated_at: "2026-12-26T12:01:00Z",
      },
    });
  });

  it("removes the checkbox when the new destination cannot run in the background", async () => {
    const puts = install("vendor/first:free", "vendor/paid-model");
    page();
    await userEvent.click(await screen.findByRole("checkbox", { name: /vendor\/first:free/ }));
    await waitFor(() => expect(screen.queryByRole("checkbox", { name: /vendor/ })).toBeNull());
    expect(puts).toHaveLength(1);
  });

  it("asks nothing for a model that is never sent to in the background", async () => {
    install("vendor/paid-model");
    page();

    await screen.findByTestId("privacy-page");
    expect(screen.queryByTestId("privacy-background")).toBeNull();
  });
});
