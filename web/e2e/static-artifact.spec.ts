import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

import { expect, test } from "@playwright/test";

test.describe("static export artifact", () => {
  test("index.html is the real exported application shell", () => {
    const html = readFileSync(join(process.cwd(), "out", "index.html"), "utf8");

    expect(html).toContain("<title>Hireex");
    expect(html).toContain('aria-label="Primary"');
    expect(html).toContain("Skip to content");
    expect(html).toContain("hireex.theme");
    expect(html).toContain('href="/jobs"');
    expect(html).toContain("Account and appearance");
    expect(html).toMatch(/<html [^>]*lang="en"[^>]*dir="ltr"[^>]*>/);
    expect(html).toContain('rel="canonical"');
    expect(html).toContain('hrefLang="en"');
    expect(html).toContain('hrefLang="ru"');
    expect(html).toContain('hrefLang="he"');
  });

  test("Russian and Hebrew editions are exported as first-class files", () => {
    const ru = readFileSync(join(process.cwd(), "out", "ru.html"), "utf8");
    expect(ru).toMatch(/<html [^>]*lang="ru"[^>]*dir="ltr"[^>]*>/);
    expect(ru).toContain('aria-label="Основная навигация"');
    expect(ru).toContain("Перейти к содержимому");
    expect(ru).toContain('href="/ru/jobs"');
    expect(ru).toContain("Аккаунт и оформление");
    expect(ru).not.toContain("Skip to content");
    expect(ru).not.toContain("Not available in this build");
    expect(ru).toContain('rel="canonical"');
    expect(ru).toContain('hrefLang="he"');

    const he = readFileSync(join(process.cwd(), "out", "he.html"), "utf8");
    expect(he).toMatch(/<html [^>]*lang="he"[^>]*dir="rtl"[^>]*>/);
    expect(he).toContain('aria-label="ניווט ראשי"');
    expect(he).toContain("דלג לתוכן");
    expect(he).toContain('href="/he/jobs"');
    expect(he).toContain("חשבון ותצוגה");
    expect(he).toContain("סביבת העבודה נטענת");
    expect(he).not.toContain("Skip to content");
    expect(he).toContain('rel="canonical"');
    expect(he).toContain('hrefLang="ru"');

    const notFound = readFileSync(join(process.cwd(), "out", "404.html"), "utf8");
    expect(notFound).toMatch(/<html [^>]*lang="en"[^>]*dir="ltr"[^>]*>/);
    expect(notFound).toContain("Page not found");
    expect(notFound).toContain("hireex.theme");
    expect(notFound).not.toContain("Страница не найдена");

    expect(existsSync(join(process.cwd(), "out", "en.html"))).toBe(false);
    expect(existsSync(join(process.cwd(), "out", "fr.html"))).toBe(false);
  });
});
