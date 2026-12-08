import { describe, expect, it } from "vitest";

import {
  LOCALE_COOKIE,
  PROPER_NOUN_KEYS,
  catalogs,
  direction,
  formatDate,
  formatNumber,
  formatRelativeTime,
  isEditionReadyPath,
  isLocale,
  localeCookie,
  localeFromPath,
  localePath,
  negotiateLocale,
  readLocaleCookie,
  resolveLocale,
  t,
  type Locale,
} from "@/i18n";
import { JOB_MESSAGE_KEYS } from "@/components/job-drawer";
import { APPLICATIONS_MESSAGE_KEYS } from "@/components/applications";
import en from "@/messages/en.json";
import he from "@/messages/he.json";
import ru from "@/messages/ru.json";

type PluralValue = Record<string, string>;
type CatalogValue = string | PluralValue;
type Catalog = Record<string, CatalogValue>;

const CATALOGS: Record<Locale, Catalog> = { en, ru, he };

function leaves(value: CatalogValue): string[] {
  return typeof value === "string" ? [value] : Object.values(value);
}

function ruPlural(count: number): string {
  return t("ru", "home.pendingCount", { count });
}

describe("feature catalog keys", () => {
  it("test_jobs_and_applications_keys_exist_in_every_catalog", () => {
    const jobsKeys = Object.values(JOB_MESSAGE_KEYS);
    const applicationsKeys = Object.values(APPLICATIONS_MESSAGE_KEYS);
    expect(jobsKeys.length).toBeGreaterThan(0);
    expect(applicationsKeys.length).toBeGreaterThan(0);
    for (const key of [...jobsKeys, ...applicationsKeys]) {
      for (const [locale, catalog] of Object.entries(CATALOGS) as [Locale, Catalog][]) {
        const value = catalog[key];
        expect(value, `${key} missing in ${locale}`).toBeDefined();
        expect(typeof value === "string" ? value.trim() : "").not.toBe("");
        if (locale !== "en") {
          expect(catalog[key], `${key} untranslated in ${locale}`).not.toBe((catalogs.en as Catalog)[key]);
        }
      }
    }
  });
});

describe("translation catalogs", () => {
  it("test_catalogs_are_complete_plural_and_rtl", () => {
    const enKeys = Object.keys(en).sort();
    const ruKeys = Object.keys(ru).sort();
    const heKeys = Object.keys(he).sort();
    expect(ruKeys).toEqual(enKeys);
    expect(heKeys).toEqual(enKeys);
    expect(enKeys.length).toBeGreaterThan(40);

    for (const [locale, catalog] of Object.entries(CATALOGS) as [Locale, Catalog][]) {
      for (const [key, value] of Object.entries(catalog)) {
        for (const leaf of leaves(value)) {
          expect(leaf.trim(), `${locale}:${key} must not be empty`).not.toBe("");
        }
        if (typeof value !== "string") {
          expect(value.other, `${locale}:${key} must carry an "other" branch`).toBeTruthy();
        }
      }
    }

    expect(Object.keys(en["home.pendingCount"]).sort()).toEqual(["one", "other"]);
    expect(Object.keys(ru["home.pendingCount"]).sort()).toEqual([
      "few",
      "many",
      "one",
      "other",
    ]);
    expect(Object.keys(he["home.pendingCount"]).sort()).toEqual(["one", "other", "two"]);

    const allowlist = new Set<string>(PROPER_NOUN_KEYS);
    for (const locale of ["ru", "he"] as const) {
      const englishPattern = locale === "ru" ? /[А-Яа-яЁё]/ : /[\u0590-\u05FF]/;
      for (const [key, value] of Object.entries(CATALOGS[locale])) {
        if (allowlist.has(key)) {
          continue;
        }
        expect(value, `${locale}:${key} must not silently reuse English`).not.toEqual(
          en[key as keyof typeof en],
        );
        for (const leaf of leaves(value)) {
          expect(leaf, `${locale}:${key} must be authored in ${locale}`).toMatch(
            englishPattern,
          );
        }
      }
    }

    expect(direction("en")).toBe("ltr");
    expect(direction("ru")).toBe("ltr");
    expect(direction("he")).toBe("rtl");

    const expected: Record<number, string> = {
      1: "1 раздел пока не готов",
      2: "2 раздела пока не готовы",
      5: "5 разделов пока не готовы",
      11: "11 разделов пока не готовы",
      21: "21 раздел пока не готов",
      22: "22 раздела пока не готовы",
      25: "25 разделов пока не готовы",
      101: "101 раздел пока не готов",
      111: "111 разделов пока не готовы",
      122: "122 раздела пока не готовы",
    };
    for (const [count, message] of Object.entries(expected)) {
      expect(ruPlural(Number(count))).toBe(message);
    }

    expect(t("he", "home.pendingCount", { count: 1 })).toBe("1 יעד עדיין לא מוכן");
    expect(t("he", "home.pendingCount", { count: 2 })).toBe("2 יעדים עדיין לא מוכנים");
    expect(t("he", "home.pendingCount", { count: 3 })).toBe("3 יעדים עדיין לא מוכנים");
    expect(t("en", "home.pendingCount", { count: 1 })).toBe(
      "1 destination is not built yet",
    );
    expect(t("en", "home.pendingCount", { count: 4 })).toBe(
      "4 destinations are not built yet",
    );
    expect(t("ru", "home.pendingCount", { count: 1234 }).replace(/[\u00A0\u202F]/g, " ")).toBe(
      "1 234 раздела пока не готовы",
    );
    expect(t("en", "home.pendingCount", { count: 1234 })).toBe(
      "1,234 destinations are not built yet",
    );
    expect(t("he", "home.pendingCount", { count: 1234 })).toBe(
      "1,234 יעדים עדיין לא מוכנים",
    );

    expect(t("en", "notFound.title")).toBe("Page not found");
    expect(t("ru", "notFound.title")).toBe("Страница не найдена");
    expect(t("he", "notFound.title")).toBe("הדף לא נמצא");
    expect(t("he", "theme.systemTitle")).toBe("ערכת נושא מערכתית");
  });

  it("test_language_review_round_uses_reviewed_strings", () => {
    expect(t("he", "nav.applications")).toBe("מועמדויות");
    expect(t("he", "nav.drawerDescription")).toBe(
      "ניווט ראשי. לחץ Escape כדי לסגור ולחזור לכפתור התפריט.",
    );
    expect(t("he", "nav.drawerDescription")).not.toContain("לחצו");
    expect(t("he", "nav.drawerNote")).toBe(
      "לצד יעדים לא זמינים מופיעה הסיבה שאי אפשר לפתוח אותם.",
    );
    expect(t("he", "home.pendingHeading")).toBe("טרם נבנו");
    expect(t("he", "nav.unavailable")).toBe("לא זמין בבנייה הזו");
    expect(t("he", "home.lede")).toContain("מוצגים כמושבתים");
    expect(t("he", "home.pendingLede")).toContain(
      "כדי שיהיה ברור איך המוצר עתיד להיראות",
    );
    expect(t("he", "theme.system")).toBe("מערכתית");
    expect(t("ru", "home.pendingLede")).toBe(
      "Эти разделы остаются на виду, чтобы был понятен состав продукта, но выбрать их нельзя — рядом указана причина.",
    );
    expect(t("ru", "nav.discovery")).toBe("Поиск");
    expect(t("ru", "onboarding.resetNote")).toBe(
      "Сброс удаляет только этот 24-часовой черновик. Сохранённый профиль и параметры настройки остаются на месте.",
    );
    expect(t("ru", "onboarding.conflictRebase", { version: 3 })).toBe(
      "Перенести мои правки на версию 3",
    );
    expect(t("ru", "onboarding.provider.ollama")).toBe("Ollama (локальная модель)");
    expect(t("ru", "onboarding.source.greenhouse")).toBe("Greenhouse");
    expect(t("ru", "onboarding.field.summary")).toBe("О себе");
    expect(t("ru", "onboarding.field.headline")).toBe("Заголовок");
    expect(t("ru", "home.queueLede")).toBe("Решения, которые предстоит принять следующими.");
    expect(t("he", "onboarding.conflictBody", { version: 2 })).toContain(
      "בצע ריבייס לגרסה 2 כדי לסיים.",
    );
    expect(t("he", "onboarding.save.saving")).toBe("שומר…");
    expect(t("he", "onboarding.retrySave")).toBe("נסה לשמור שוב");
    expect(t("he", "onboarding.resetNote")).toBe(
      "האיפוס מוחק רק את הטיוטה ל־24 שעות. הפרופיל השמור והגדרות החיפוש נשארים.",
    );
    expect(t("he", "onboarding.field.headline")).toBe("כותרת מקצועית");
    expect(t("he", "onboarding.mode.remote")).toBe("מרוחק");
    expect(t("he", "onboarding.field.roles")).toBe("תפקידים רצויים");
    expect(t("he", "home.queueLede")).toBe("ההחלטות שאפשר לטפל בהן עכשיו.");
    expect(t("ru", "onboarding.settingsPendingNoProfile")).toBe(
      "Данные профиля не записаны, и параметры настройки тоже. Повторите то же сохранение.",
    );
    expect(t("ru", "onboarding.finishUnresolved", { step: "Профиль" })).toBe(
      "Завершение заблокировано: шаг «Профиль» ещё не выполнен. Завершите его или пропустите осознанно.",
    );
    expect(t("ru", "onboarding.saveFailed")).toContain("прежде чем покинуть шаг");
    expect(t("ru", "onboarding.saveTimeout")).toContain("заняло слишком много времени");
    expect(t("ru", "onboarding.commitTimeout")).toContain("заняло слишком много времени");
    expect(t("ru", "onboarding.error.timeout")).toContain("заняло слишком много времени");
    expect(t("ru", "onboarding.extractionWarningsBody")).toContain(
      "разбор документов, который ещё не подключён",
    );
    expect(t("ru", "onboarding.error.extraction_unavailable")).toContain(
      "разбор документов, который ещё не подключён",
    );
    expect(t("ru", "onboarding.error.extraction_failed")).toBe(
      "Не удалось извлечь данные. Вставьте текст или заполните данные вручную.",
    );
    expect(t("ru", "home.sampleItemBody")).toBe(
      "Это синтетические данные, а не реальная вакансия и не результат Jobs API.",
    );
    expect(t("ru", "home.sampleQueueNote")).toContain("реальный профиль");
  });

  it("test_translation_runtime_interpolates_and_throws_without_english_fallback", () => {    expect(isLocale("en")).toBe(true);
    expect(isLocale("ru")).toBe(true);
    expect(isLocale("he")).toBe(true);
    expect(isLocale("fr")).toBe(false);
    expect(isLocale("en-US")).toBe(false);

    expect(t("en", "home.destinationsRatio", { available: 1, total: 6 })).toBe("1 of 6");
    expect(t("ru", "home.destinationsRatio", { available: 1, total: 6 })).toBe("1 из 6");
    expect(t("he", "home.destinationsRatio", { available: 1, total: 6 })).toBe(
      "1 מתוך 6",
    );
    expect(t("ru", "account.title", { label: "Участник" })).toBe("Учётная запись: Участник");
    expect(t("ru", "nav.jobs")).not.toBe("Jobs");
    expect(t("he", "nav.jobs")).not.toBe("Jobs");
    expect(t("he", "nav.jobs")).toBe("משרות");

    expect(() => t("ru", "nav.missing" as never)).toThrow(/nav\.missing/);
    expect(() => t("ru", "nav.missing" as never)).toThrow(/ru/);
    expect(() => t("fr" as Locale, "nav.today")).toThrow(/fr/);
    expect(() => t("fr" as Locale, "nav.today")).toThrow(/nav\.today/);
    expect(() => t("ru", "account.title", {})).toThrow(/account\.title/);
    expect(() => t("ru", "account.title", {})).toThrow(/label/);
    expect(() => t("ru", "home.pendingCount")).toThrow(/count/);
  });
});

describe("locale edition routing", () => {
  it("test_locale_paths_are_prefix_free_and_reject_external_urls", () => {
    expect(localeFromPath("/")).toBe("en");
    expect(localeFromPath("/jobs")).toBe("en");
    expect(localeFromPath("/rules")).toBe("en");
    expect(localeFromPath("/english")).toBe("en");
    expect(localeFromPath("/ru")).toBe("ru");
    expect(localeFromPath("/ru/")).toBe("ru");
    expect(localeFromPath("/ru/jobs")).toBe("ru");
    expect(localeFromPath("/he/settings?tab=a#top")).toBe("he");
    expect(localeFromPath("/fr")).toBe("en");

    expect(isEditionReadyPath("/")).toBe(true);
    expect(isEditionReadyPath("/?tab=1#top")).toBe(true);
    expect(isEditionReadyPath("/onboarding")).toBe(true);
    expect(isEditionReadyPath("/ru/onboarding")).toBe(false);
    expect(isEditionReadyPath("/jobs")).toBe(true);
    expect(isEditionReadyPath("/jobs?page=2")).toBe(true);
    expect(isEditionReadyPath("/ru/jobs")).toBe(false);
    expect(isEditionReadyPath("/ru")).toBe(false);

    expect(localePath("en", "/")).toBe("/");
    expect(localePath("en", "/ru")).toBe("/");
    expect(localePath("en", "/ru/jobs?q=1#top")).toBe("/jobs?q=1#top");
    expect(localePath("ru", "/")).toBe("/ru");
    expect(localePath("ru", "/jobs")).toBe("/ru/jobs");
    expect(localePath("ru", "/he/jobs?q=1#top")).toBe("/ru/jobs?q=1#top");
    expect(localePath("he", "/")).toBe("/he");
    expect(localePath("he", "/ru")).toBe("/he");
    expect(localePath("he", "/settings?tab=b")).toBe("/he/settings?tab=b");

    expect(() => localePath("ru", "https://evil.test/ru")).toThrow(/external/i);
    expect(() => localePath("ru", "//evil.test/ru")).toThrow(/external/i);
    expect(() => localePath("ru", "javascript:alert(1)")).toThrow(/external/i);
    expect(() => localePath("ru", "/\\evil.test")).toThrow(/backslash|external/i);
    expect(localePath("ru", "/jobs/remote-role")).toBe("/ru/jobs/remote-role");
    expect(localePath("en", "/rules?next=%2Fjobs")).toBe("/rules?next=%2Fjobs");
    expect(() => localePath("ru", "relative/path")).toThrow(/internal|absolute/i);
    expect(() => localePath("fr" as Locale, "/")).toThrow(/fr/);
  });

  it("test_accept_language_negotiation_honors_q_values", () => {
    expect(negotiateLocale("ru-RU,ru;q=0.9,en;q=0.8")).toBe("ru");
    expect(negotiateLocale("fr-FR,fr;q=1, he;q=0.7")).toBe("he");
    expect(negotiateLocale("ru;q=0.2, he;q=0.9")).toBe("he");
    expect(negotiateLocale("en;q=0.3, ru;q=0.5")).toBe("ru");
    expect(negotiateLocale("he;q=0")).toBe("en");
    expect(negotiateLocale("de, fr;q=0.8")).toBe("en");
    expect(negotiateLocale("*;q=0.5")).toBe("en");
    expect(negotiateLocale("")).toBe("en");
    expect(negotiateLocale(null)).toBe("en");
    expect(negotiateLocale(undefined)).toBe("en");
    expect(negotiateLocale("garbage;;;q=x, ru;q=0.4")).toBe("ru");
    expect(negotiateLocale("he;q=0.9,ru;q=0.9")).toBe("he");
    expect(negotiateLocale("ru;q=0.6,he;q=0.4", "he")).toBe("ru");
  });

  it("test_cookie_and_resolution_precedence", () => {
    expect(LOCALE_COOKIE).toBe("hireex.locale");
    expect(readLocaleCookie("a=1; hireex.locale=ru; b=2")).toBe("ru");
    expect(readLocaleCookie("hireex.locale=fr")).toBeNull();
    expect(readLocaleCookie("hireex.locale=en")).toBe("en");
    expect(readLocaleCookie("")).toBeNull();
    expect(readLocaleCookie(null)).toBeNull();

    const cookie = localeCookie("he");
    expect(cookie).toContain("hireex.locale=he");
    expect(cookie).toContain("Path=/");
    expect(cookie).toContain("SameSite=Lax");
    expect(() => localeCookie("fr" as Locale)).toThrow(/fr/);

    expect(
      resolveLocale({ pathname: "/ru", stored: "en", cookie: "en", acceptLanguage: "en" }),
    ).toBe("ru");
    expect(resolveLocale({ pathname: "/he/x", stored: "en" })).toBe("he");
    expect(resolveLocale({ pathname: "/", stored: "he" })).toBe("he");
    expect(resolveLocale({ pathname: "/", cookie: "ru", acceptLanguage: "he" })).toBe("ru");
    expect(resolveLocale({ pathname: "/", acceptLanguage: "he" })).toBe("he");
    expect(resolveLocale({ pathname: "/", stored: "fr", cookie: "fr", acceptLanguage: "fr" })).toBe(
      "en",
    );
    expect(resolveLocale({ pathname: "/", acceptLanguage: "fr" })).toBe("en");
  });
});

describe("locale-aware Intl formatting", () => {
  it("test_number_date_and_relative_time_follow_active_locale", () => {
    const normalize = (value: string) => value.replace(/[\u00A0\u202F]/g, " ");
    expect(normalize(formatNumber("en", 1234.5))).toBe("1,234.5");
    expect(normalize(formatNumber("ru", 1234.5))).toBe("1 234,5");
    expect(normalize(formatNumber("he", 1234.5))).toBe("1,234.5");

    const date = new Date(Date.UTC(2026, 11, 7));
    expect(
      formatDate("en", date, { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" }),
    ).toBe("December 7, 2026");
    expect(
      formatDate("ru", date, { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" }),
    ).toBe("7 декабря 2026 г.");
    expect(
      formatDate("he", date, { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" }),
    ).toBe("7 בדצמבר 2026");

    const localDate = new Date(2026, 11, 7, 12, 0, 0);
    expect(formatDate("ru", localDate)).toBe(
      new Intl.DateTimeFormat("ru", {
        day: "numeric",
        month: "long",
        year: "numeric",
      }).format(localDate),
    );

    expect(formatRelativeTime("en", -1, "day")).toBe("yesterday");
    expect(formatRelativeTime("ru", -1, "day")).toBe("вчера");
    expect(formatRelativeTime("he", -1, "day")).toBe("אתמול");
    expect(formatRelativeTime("ru", -3, "day")).toBe("3 дня назад");
    expect(formatRelativeTime("he", -3, "day")).toBe("לפני 3 ימים");
    expect(formatRelativeTime("en", 2, "hour")).toBe("in 2 hours");
    expect(formatRelativeTime("ru", 2, "hour")).toBe("через 2 часа");

    expect(formatNumber("ru", 10)).toBe("10");
    expect(catalogs.ru["nav.today"]).toBe("Сегодня");
  });
});
