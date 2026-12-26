import { afterEach, expect, it, vi } from "vitest";

afterEach(() => {
  vi.restoreAllMocks();
  sessionStorage.clear();
  vi.resetModules();
});

it("keeps a document's position but advances past its 20-row page on reload", async () => {
  const first = await import("@/lib/demo-jobs");
  const initial = first.demoStart(100);
  expect(first.demoStart(100)).toBe(initial);
  const shuffled = first.demoStart(100, true);
  expect(first.demoStart(100)).toBe(shuffled);
  expect((shuffled - initial + 100) % 100).toBe(23);
  expect(Object.values(sessionStorage)).toEqual([String(shuffled)]);

  // A fresh document loads the module again, keeping only tab storage.
  vi.resetModules();
  const second = await import("@/lib/demo-jobs");
  expect(second.demoStart(100)).toBe((shuffled + 23) % 100);
});

it("keeps the shuffle available when tab storage is blocked", async () => {
  const { demoStart } = await import("@/lib/demo-jobs");
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("blocked"); });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("blocked"); });
  const start = demoStart(23);
  expect(demoStart(23)).toBe(start);
  expect(demoStart(23, true)).not.toBe(start);
});
