import { afterEach, describe, expect, it, vi } from "vitest";
import { profileReadiness, readProfileReadiness } from "@/lib/profile-readiness";

const empty = { full_name: null, headline: null, seniority: null, summary: null, role_titles: [], locations: [], work_modes: [], skills: [], dealbreakers: [], salary: null, equity: null };
afterEach(() => vi.unstubAllGlobals());

describe("Explicit saved-profile contract", () => {
  it.each([
    [null, "unavailable"],
    [{ initialized: true, ready: true, sample_data: true }, "unavailable"],
    [{ version: "1", profile: { headline: "Engineer" } }, "unavailable"],
    [{ version: 0, profile: empty }, "missing"],
    [{ version: 7, profile: empty }, "missing"],
    [{ version: 1, profile: {} }, "unavailable"],
    [{ version: 1, profile: { headline: "   " } }, "unavailable"],
    [{ version: 1, profile: { headline: "Engineer", skills: [false] } }, "unavailable"],
    [{ version: 1, profile: { ...empty, skills: ["TypeScript"] } }, "ready"],
    [{ version: 1, profile: { ...empty, salary: { minimum: 0 } } }, "unavailable"],
  ])("validates %j without trusting installation flags", (body, expected) => {
    expect(profileReadiness(body)).toBe(expected);
  });

  it("reads only the authenticated saved snapshot without cache and fails closed on an HTTP error", async () => {
    const fetcher = vi.fn(async () => new Response("{}", { status: 503 }));
    vi.stubGlobal("fetch", fetcher);
    expect(await readProfileReadiness(new AbortController().signal)).toBe("unavailable");
    expect(fetcher).toHaveBeenCalledWith("/api/settings/profile", expect.objectContaining({ cache: "no-store", signal: expect.any(AbortSignal) }));
  });
});
