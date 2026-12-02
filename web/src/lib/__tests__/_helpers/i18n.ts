/* Shared spec helper: assert that every required i18n key is present in
 * en/ru/he for a given namespace inside the admin messages bundle.
 *
 * Extracted from admin-invite-hooks.spec.ts + admin-invitations-history.spec.ts
 * to retire a Sonar S4144 duplicate-block report (61 lines × 2 vs 39 lines).
 * Both specs were stamping out the same describe/forEach/expect tree against
 * different REQUIRED_KEYS arrays — only the suite name and the keys
 * differed. Calling this once per spec keeps them isolated yet
 * self-contained: a missing key still pins the failure to the right
 * locale/key, and the suite description still names the ticket.
 */
import { describe, expect, it } from "vitest";

export const ADMIN_LOCALES = ["en", "ru", "he"] as const;

/** Inner-namespace selector — admin.json is keyed `<section>: { ... }`. */
export type AdminSection = "invitations";

/** Drive ``describe(suiteLabel, ...)`` that walks the locale list and asserts
 *  every key in ``requiredKeys`` exists in
 *  ``messages/<locale>/admin.json::<section>``.
 */
export function expectAdminI18nKeysPresent(
  suiteLabel: string,
  section: AdminSection,
  requiredKeys: readonly string[],
): void {
  describe(suiteLabel, () => {
    for (const locale of ADMIN_LOCALES) {
      it(`every required key exists in ${locale}`, async () => {
        const mod = await import(`../../../../messages/${locale}/admin.json`);
        const bundle = (mod.default ?? mod)[section] as Record<string, string>;
        for (const key of requiredKeys) {
          expect(
            bundle[key],
            `missing ${locale}.admin.${section}.${key}`,
          ).toBeDefined();
        }
      });
    }
  });
}
