import { describe, expect, it } from "vitest";

import {
  isActivePath,
  NAVIGATION,
  NAVIGATION_GROUPS,
  NAVIGATION_SHORTCUT_TARGETS,
  navigationFor,
  type NavigationGroupId,
} from "@/components/navigation";
import { catalogs, t } from "@/i18n";

const EXPECTED: Record<NavigationGroupId, string[]> = {
  today: ["today"],
  work: ["jobs"],
  discover: ["agent"],
  insights: ["insights", "notifications"],
  account: ["settings", "data", "account", "operator", "admin"],
};

describe("navigation groups", () => {
  it("test_navigation_is_grouped_in_product_order", () => {
    expect(NAVIGATION_GROUPS.map((group) => group.id)).toEqual([
      "today",
      "work",
      "discover",
      "insights",
      "account",
    ]);
    expect(
      NAVIGATION_GROUPS.filter((group) => group.defaultExpanded).map((group) => group.id),
    ).toEqual(["today", "work", "discover", "insights", "account"]);

    expect(
      NAVIGATION_GROUPS.map((group) => [
        group.id,
        NAVIGATION.filter((item) => item.group === group.id).map((item) => item.id),
      ]),
    ).toEqual(Object.entries(EXPECTED));

    expect(NAVIGATION).toHaveLength(10);
    for (const item of NAVIGATION) {
      expect(EXPECTED[item.group]).toContain(item.id);
    }
  });

  it.each([
    ["/ru/triage", "jobs"], ["/he/archived?job=1", "jobs"], ["/applications", "jobs"],
    ["/ru/score", "agent"], ["/he/discovery", "agent"], ["/ingest", "agent"],
  ])("marks the workbench for %s as current", (pathname, id) => {
    expect(NAVIGATION.filter((item) => isActivePath(item, pathname)).map((item) => item.id)).toEqual([id]);
  });

  it("test_every_group_has_a_translated_header", () => {
    const expected: Record<NavigationGroupId, [string, string, string]> = {
      today: ["Today", "Сегодня", "היום"],
      work: ["Work", "Работа", "עבודה"],
      discover: ["Discover", "Поиск", "גילוי"],
      insights: ["Insights", "Аналитика", "תובנות"],
      account: ["Account", "Учётная запись", "חשבון"],
    };
    for (const group of NAVIGATION_GROUPS) {
      const [en, ru, he] = expected[group.id];
      expect(t("en", group.labelKey)).toBe(en);
      expect(t("ru", group.labelKey)).toBe(ru);
      expect(t("he", group.labelKey)).toBe(he);
    }
  });

  it("test_renamed_labels_replace_jargon_in_every_catalog", () => {
    const renames: Record<string, [string, string, string]> = {
      "nav.triage": ["Review", "Проверка", "בדיקה"],
      "nav.ingest": ["Collect", "Сбор", "איסוף"],
      "nav.score": ["Match", "Совпадение", "התאמה"],
      "nav.agent": ["Agent", "Агент", "סוכן"],
      "nav.insights": ["Progress", "Прогресс", "התקדמות"],
      "nav.operator": ["System", "Система", "מערכת"],
      "nav.data": ["Privacy", "Приватность", "פרטיות"],
    };
    for (const [key, [en, ru, he]] of Object.entries(renames)) {
      expect(catalogs.en[key as keyof typeof catalogs.en]).toBe(en);
      expect(catalogs.ru[key as keyof typeof catalogs.ru]).toBe(ru);
      expect(catalogs.he[key as keyof typeof catalogs.he]).toBe(he);
    }
  });

  it("test_workbench_keeps_one_jobs_destination_with_deep_link_targets", () => {
    const ids = NAVIGATION.map((item) => item.id);
    expect(ids).toContain("jobs");
    expect(ids).not.toContain("triage");
    expect(ids).not.toContain("applications");

    const byChord = new Map(NAVIGATION_SHORTCUT_TARGETS.map((target) => [target.chord, target]));
    expect(byChord.get("g t")?.href).toBe("/triage");
    expect(byChord.get("g a")?.href).toBe("/applications");
    expect(byChord.get("g j")?.href).toBe("/jobs");
  });

  it("test_one_agent_destination_preserves_all_legacy_shortcuts", () => {
    expect(navigationFor({ role: "owner" }).map((item) => item.id)).toEqual([
      "today",
      "jobs",
      "agent",
      "insights",
      "notifications",
      "settings",
      "data",
      "account",
      "operator",
      "admin",
    ]);
    expect(NAVIGATION_SHORTCUT_TARGETS.map((target) => target.href)).toEqual(
      expect.arrayContaining(["/triage", "/applications", "/discovery", "/ingest", "/score"]),
    );
  });

  it("test_admin_items_stay_withheld_from_members", () => {
    const memberIds = navigationFor({ role: "member" }).map((item) => item.id);
    expect(memberIds).not.toContain("operator");
    expect(memberIds).not.toContain("admin");
    expect(navigationFor({ role: "owner" }).map((item) => item.id)).toContain("admin");
  });
});
