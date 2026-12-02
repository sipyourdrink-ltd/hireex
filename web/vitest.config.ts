/* Vitest config for the web/src unit tests.
 *
 * The Playwright e2e suite under web/tests/e2e/ stays the
 * authoritative cross-cutting flow check. Vitest fills the gap for
 * pure-function unit tests that do not need a real browser — auth-
 * proxy logic, parsers, formatters, etc.
 *
 * Node environment ships an undici-backed Fetch that correctly
 * preserves Set-Cookie headers in ``Headers.getSetCookie()``. The
 * Edge-runtime route handlers under test only consume Fetch
 * primitives (no DOM APIs), so node is the right environment.
 */
import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

export default defineConfig({
  resolve: {
    // Mirror the Next.js `@/` path alias so unit specs can import the
    // same way production code does without each test re-stating the
    // relative path. Pointing at `web/src` keeps the alias scoped to
    // the package, matching `tsconfig.json`'s `paths` entry.
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  test: {
    environment: "node",
    // Match both .ts and .tsx specs so component-shaped specs (MT-873
    // data-table primitives) co-locate with the existing pure-logic
    // specs without each ticket re-tweaking the include list.
    include: ["src/**/__tests__/**/*.spec.{ts,tsx}"],
    exclude: [
      "node_modules/**",
      "tests/e2e/**",
      // excluded-pending-legal: imports modules not in this tree
      "src/hooks/__tests__/use-filters-coexistence.spec.ts",
      "src/components/ai/__tests__/ai-markdown.spec.ts",
      "src/components/ops/__tests__/ops-logs-drawer.spec.tsx",
    ],
    // The default Vitest pool ('forks') spins up a fresh global per
    // file so the tests stay isolated.
    globals: false,
  },
});
