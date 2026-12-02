/* MT-923 — pricing locale cap-number snapshot.
 *
 * Asserts that en/ru/he use the SAME number for any cap mentioned in
 * the load-bearing pricing copy:
 *
 *   • ``app.anchors.cap_hit_free_to_plus``       — Free daily cap (3)
 *   • ``app.anchors.cap_hit_plus_to_pro``        — Plus daily cap (30)
 *   • ``app.anchors.scroll_end_free_to_plus``    — Plus daily cap (30)
 *   • ``app.anchors.scroll_end_plus_to_pro``     — Plus daily cap (30)
 *
 * Background:
 *   When the Free cap dropped from 20 → 3, the EN baseline got
 *   updated but RU/HE were translated from the older EN source and
 *   shipped "20" while EN shipped "3". A user reading the cap-hit
 *   strip in Russian was told "we showed you 20" while /pricing
 *   advertised "3 records in the daily Briefing" — a trust-killer
 *   on the most expensive page in the funnel.
 *
 *   Ground truth lives in ``core/billing/plans.py::DEFAULT_PLANS``
 *   (Free.ranked_jobs_per_day = 3, Plus.ranked_jobs_per_day = 30).
 *   This test mirrors the constants here so a future cap change
 *   red-flags the locale drift at CI time without spinning up a
 *   Python interpreter.
 */
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const HERE = dirname(fileURLToPath(import.meta.url));
const MESSAGES_DIR = resolve(HERE, "../../../messages");

const LOCALES = ["en", "ru", "he"] as const;
type Locale = (typeof LOCALES)[number];

interface AnchorsBundle {
  anchors: Record<string, string>;
}

function loadAnchors(locale: Locale): Record<string, string> {
  const raw = readFileSync(`${MESSAGES_DIR}/${locale}/app.json`, "utf8");
  const parsed = JSON.parse(raw) as AnchorsBundle;
  return parsed.anchors;
}

/** Numbers we expect every locale to mention verbatim in the cited
 *  anchor key. Mirrors ``core/billing/plans.py::DEFAULT_PLANS``. */
const EXPECTED: ReadonlyArray<{ key: string; n: string }> = [
  // Free daily cap.
  { key: "cap_hit_free_to_plus", n: "3" },
  // Plus daily cap — referenced as "30 a day shortlist" / "next 30".
  { key: "cap_hit_free_to_plus", n: "30" },
  { key: "cap_hit_plus_to_pro", n: "30" },
  { key: "scroll_end_free_to_plus", n: "30" },
  { key: "scroll_end_plus_to_pro", n: "30" },
];


describe("pricing locale cap-number consistency", () => {
  for (const locale of LOCALES) {
    describe(locale, () => {
      const anchors = loadAnchors(locale);

      for (const { key, n } of EXPECTED) {
        it(`${key} contains "${n}"`, () => {
          const copy = anchors[key];
          expect(copy, `missing ${locale}/anchors.${key}`).toBeTruthy();
          // We assert the literal number string is present in the copy.
          // A regression that ships "20" or "25" instead of "3" lights
          // up here BEFORE it lands on the public /pricing surface.
          expect(
            copy,
            `expected "${n}" in ${locale}/anchors.${key}, got: ${copy}`,
          ).toContain(n);
        });
      }
    });
  }

  it("cap_hit_free_to_plus does not mention any stale cap (20 / 25)", () => {
    // Defence in depth: pin the OLD numbers as forbidden so a future
    // copy refresh that re-introduces "20" or "25" red-flags here.
    const STALE = ["20", "25"];
    for (const locale of LOCALES) {
      const anchors = loadAnchors(locale);
      const copy = anchors.cap_hit_free_to_plus ?? "";
      for (const stale of STALE) {
        // Word-boundary check: "30" must NOT trigger because of "20".
        // We only fail if a standalone stale number is present. A
        // regex with negative lookbehind would be over-engineering;
        // the current copy contains "30" as the Plus cap so it is
        // safe to substring-test "20" / "25" because none of the
        // legitimate numbers are substrings of those.
        expect(
          copy.includes(` ${stale}`) || copy.includes(`${stale} `),
          `${locale}/cap_hit_free_to_plus must not mention stale cap "${stale}", got: ${copy}`,
        ).toBe(false);
      }
    }
  });
});
