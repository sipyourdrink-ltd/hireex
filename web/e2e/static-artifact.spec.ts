import { readFileSync } from "node:fs";
import { join } from "node:path";

import { expect, test } from "@playwright/test";

test.describe("static export artifact", () => {
  test("index.html is the real exported application shell", () => {
    const html = readFileSync(join(process.cwd(), "out", "index.html"), "utf8");

    expect(html).toContain("<title>Hireex");
    expect(html).toContain('aria-label="Primary"');
    expect(html).toContain("Skip to content");
    expect(html).toContain("hireex.theme");
    expect(html).toContain("Not available in this build");
  });
});
