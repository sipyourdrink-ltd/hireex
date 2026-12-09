import type { Metadata } from "next";
import { readFileSync } from "node:fs";
import path from "node:path";
import { notFound } from "next/navigation";

import LegalPage, {
  LEGAL_DOCUMENTS,
  isLegalDocument,
  legalCopy,
  type LegalDocument,
} from "@/components/legal";
import { isLocale, t } from "@/i18n";

export const dynamicParams = false;

const LOCALIZED_LANGUAGES = ["ru", "he"] as const;

export function generateStaticParams(): { lang: string; document: LegalDocument }[] {
  return LOCALIZED_LANGUAGES.flatMap((lang) =>
    LEGAL_DOCUMENTS.map((document) => ({ lang, document })),
  );
}

function readLegalMarkdown(document: LegalDocument): string {
  return readFileSync(
    path.resolve(process.cwd(), "..", "docs", "legal", `${document}.md`),
    "utf8",
  );
}

export async function generateMetadata({
  params,
}: {
  params: Promise<{ lang: string; document: string }>;
}): Promise<Metadata> {
  const { lang, document } = await params;
  if (!isLocale(lang) || lang === "en" || !isLegalDocument(document)) {
    notFound();
  }
  return {
    title: `${legalCopy(lang, `doc.${document}`)} — ${t(lang, "app.name")}`,
    alternates: {
      canonical: `/${lang}/legal/${document}`,
      languages: {
        en: `/legal/${document}`,
        ru: `/ru/legal/${document}`,
        he: `/he/legal/${document}`,
      },
    },
  };
}

export default async function LocalizedLegalPage({
  params,
}: {
  params: Promise<{ lang: string; document: string }>;
}) {
  const { lang, document } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  if (!isLegalDocument(document)) {
    notFound();
  }
  return <LegalPage document={document} locale={lang} markdown={readLegalMarkdown(document)} />;
}
