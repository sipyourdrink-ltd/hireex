import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const webRoot = join(dirname(fileURLToPath(import.meta.url)), "..");

function read(relativePath: string): string {
  return readFileSync(join(webRoot, relativePath), "utf8");
}

describe("frontend toolchain", () => {
  it("test_frontend_scripts_exist", () => {
    const manifest = JSON.parse(read("package.json")) as {
      scripts?: Record<string, string>;
      dependencies?: Record<string, string>;
      devDependencies?: Record<string, string>;
    };

    expect(manifest.scripts).toMatchObject({
      dev: "next dev",
      build: "next build",
      typecheck: "tsc --noEmit",
      lint: "eslint .",
      test: "vitest run",
      "test:e2e": "playwright test",
    });

    expect(manifest.dependencies).toMatchObject({
      next: "16.5.0",
      react: "19.3.1",
      "react-dom": "19.3.1",
    });
    expect(manifest.devDependencies).toMatchObject({
      shadcn: "4.23.1",
      vitest: expect.any(String),
      "@playwright/test": expect.any(String),
    });

    const apiBase = read("lib/api-base.ts");
    expect(apiBase).toContain("NEXT_PUBLIC_API_BASE");
    expect(apiBase).toMatch(/["']\/api["']/);
  });

  it("test_static_export_configuration", () => {
    const nextConfig = read("next.config.ts");
    expect(nextConfig).toContain("NEXT_OUTPUT");
    expect(nextConfig).toMatch(/output\s*:/);
    expect(nextConfig).toMatch(/["']export["']/);
    expect(nextConfig).toMatch(/unoptimized\s*:\s*true/);

    const postcssConfig = read("postcss.config.mjs");
    expect(postcssConfig).toContain("@tailwindcss/postcss");

    expect(existsSync(join(webRoot, "app/layout.tsx"))).toBe(true);
    expect(existsSync(join(webRoot, "app/page.tsx"))).toBe(true);
    expect(existsSync(join(webRoot, "vitest.config.mts"))).toBe(true);
  });
});
