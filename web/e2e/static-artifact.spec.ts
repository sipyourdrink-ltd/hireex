import { readFileSync } from "node:fs";
import { join } from "node:path";

import { expect, test } from "@playwright/test";

test.describe("static export artifact", () => {
  test("index.html is the real exported smoke page with the API base", () => {
    const html = readFileSync(join(process.cwd(), "out", "index.html"), "utf8");

    expect(html).toContain("Hireex web toolchain");
    expect(html).toContain("<code>/api</code>");
    expect(html).toContain("static export");
  });
});
