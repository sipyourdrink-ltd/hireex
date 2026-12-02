/* InfoChip — pure-logic unit tests.
 *
 * The component itself wraps `<InfoTip>` (already covered by manual
 * usage across the app). What can regress silently is:
 *
 *   1. The locale resolver — a typo in the prefix check would break
 *      RU operators silently because the EN copy would still render.
 *   2. The bundled JSON copy — the operator-facing scope of this
 *      change is "every ID required by the ticket has EN + RU
 *      strings". A missing key would render `null` at the call site
 *      and the chip would silently disappear in production.
 *
 * We therefore avoid `@testing-library/react` (the repo's vitest
 * config runs in the bare ``node`` environment) and instead exercise
 * `resolveLang` directly + assert on the JSON map.
 */
import { describe, expect, it } from "vitest";

import { INFO_CHIP_COPY, resolveLang } from "../info-chip-data";

const REQUIRED_IDS = [
  "plans.runs_per_day",
  "plans.ranked_jobs_per_day",
  "plans.monthly_credit_cents",
  "plans.advanced_edit",
  "plans.retention_days",
  "webhooks.signing_secret",
  "webhooks.last_event_id",
  "settings.feature_flag",
  "users.impersonate",
  "users.reset_wallet",
  "users.refresh_or_key",
  "pricing.markup_floor",
  "pricing.charged_cents",
  "monitoring.cost_canary_threshold",
] as const;

describe("resolveLang", () => {
  it("honours the explicit override when caller passes one", () => {
    expect(resolveLang("en-US", "ru")).toBe("ru");
    expect(resolveLang("ru", "en")).toBe("en");
  });

  it("collapses any en-* / he-* / fr-* into 'en'", () => {
    expect(resolveLang("en")).toBe("en");
    expect(resolveLang("en-US")).toBe("en");
    expect(resolveLang("he")).toBe("en");
    expect(resolveLang("fr-FR")).toBe("en");
    expect(resolveLang("")).toBe("en");
  });

  it("recognises Russian under any 'ru-*' prefix", () => {
    expect(resolveLang("ru")).toBe("ru");
    expect(resolveLang("RU")).toBe("ru");
    expect(resolveLang("ru-RU")).toBe("ru");
  });
});

describe("INFO_CHIP_COPY map", () => {
  it("has EN + RU strings for every operator-confusing surface", () => {
    for (const id of REQUIRED_IDS) {
      const entry = INFO_CHIP_COPY[id];
      expect(entry, `missing entry: ${id}`).toBeDefined();
      expect(typeof entry.en, `missing EN copy: ${id}`).toBe("string");
      expect(entry.en.length, `empty EN copy: ${id}`).toBeGreaterThan(0);
      expect(typeof entry.ru, `missing RU copy: ${id}`).toBe("string");
      expect(entry.ru.length, `empty RU copy: ${id}`).toBeGreaterThan(0);
    }
  });

  it("never ships HTML in the copy strings (plain text only)", () => {
    for (const [id, entry] of Object.entries(INFO_CHIP_COPY)) {
      // The InfoTip primitive renders the content directly, so a
      // stray ``<script>`` would render as text — but a markdown-y
      // copy edit could still slip an open angle bracket in. Catch
      // it here so the operator never sees raw markup mid-tooltip.
      expect(entry.en, `HTML leaked into ${id}.en`).not.toMatch(/<[a-z]/i);
      expect(entry.ru, `HTML leaked into ${id}.ru`).not.toMatch(/<[a-z]/i);
    }
  });
});
