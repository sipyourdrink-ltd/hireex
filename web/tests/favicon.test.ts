import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const webRoot = join(dirname(fileURLToPath(import.meta.url)), "..");

describe("local favicon", () => {
  it("uses a grey Hireex variant in every root layout", () => {
    for (const layout of ["app/(en)/layout.tsx", "app/(localized)/[lang]/layout.tsx"]) {
      expect(readFileSync(join(webRoot, layout), "utf8")).toContain("/favicon-local.svg");
    }
    const icon = readFileSync(join(webRoot, "public/favicon-local.svg"), "utf8");
    expect(icon).toContain("#6E6759");
    expect(icon).toContain("#ECE3D2");
  });
});
