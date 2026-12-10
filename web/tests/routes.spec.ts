import { readFileSync } from "node:fs";
import path from "node:path";
import { createElement } from "react";

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({
  notFound: () => {
    throw new Error("NEXT_NOT_FOUND");
  },
}));

import EnglishLegalPage, {
  generateStaticParams as englishLegalParams,
} from "@/app/(en)/legal/[document]/page";
import LocalizedLegalPage, {
  generateStaticParams as localizedLegalParams,
} from "@/app/(localized)/[lang]/legal/[document]/page";
import LegalPage, { LEGAL_DOCUMENTS } from "@/components/legal";

function readDoc(document: string): string {
  return readFileSync(path.resolve(process.cwd(), "..", "docs", "legal", `${document}.md`), "utf8");
}

afterEach(cleanup);

describe("legal pages", () => {
  it.each(LEGAL_DOCUMENTS)("renders the %s draft as titled sections", (document) => {
    render(
      createElement(LegalPage, { document, locale: "en", markdown: readDoc(document) }),
    );

    expect(screen.getByRole("heading", { level: 1 }).textContent).toMatch(
      /Privacy Policy|Terms of Use/,
    );
    expect(screen.getAllByRole("heading", { level: 2 }).length).toBeGreaterThan(0);
    expect(screen.getByText(/self-hosted/i)).toBeTruthy();
    expect(screen.queryByText(/@example\./)).toBeNull();
  });

  it("serves both documents in the English export", () => {
    expect(englishLegalParams().map((params) => params.document)).toEqual([
      "privacy",
      "terms",
    ]);
  });

  it("serves both documents for ru and he, with English covered by the (en) group", () => {
    const params = localizedLegalParams();
    expect(params).toEqual([
      { lang: "ru", document: "privacy" },
      { lang: "ru", document: "terms" },
      { lang: "he", document: "privacy" },
      { lang: "he", document: "terms" },
    ]);

    const english = englishLegalParams().map((entry) => ({
      lang: "en",
      document: entry.document,
    }));
    const covered = new Set([...english, ...params].map((entry) => `${entry.lang}:${entry.document}`));
    for (const lang of ["en", "ru", "he"]) {
      for (const document of LEGAL_DOCUMENTS) {
        expect(covered.has(`${lang}:${document}`)).toBe(true);
      }
    }
  });

  it("is reachable through the route modules", async () => {
    render(
      await EnglishLegalPage({ params: Promise.resolve({ document: "privacy" }) }),
    );
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Privacy Policy");

    cleanup();

    render(
      await LocalizedLegalPage({ params: Promise.resolve({ lang: "he", document: "terms" }) }),
    );
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Terms of Use");
    expect(screen.getByText(/הנוסח המחייב/)).toBeTruthy();
  });
});
