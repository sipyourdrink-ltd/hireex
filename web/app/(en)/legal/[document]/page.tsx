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
import { t } from "@/i18n";

export const dynamicParams = false;

export function generateStaticParams(): { document: LegalDocument }[] {
  return LEGAL_DOCUMENTS.map((document) => ({ document }));
}

/** Legal drafts live at the repo root; they are baked in at build time. */
function readLegalMarkdown(document: LegalDocument): string {
  return readFileSync(
    path.resolve(process.cwd(), "..", "docs", "legal", `${document}.md`),
    "utf8",
  );
}

export async function generateMetadata({
  params,
}: {
  params: Promise<{ document: string }>;
}): Promise<Metadata> {
  const { document } = await params;
  if (!isLegalDocument(document)) {
    notFound();
  }
  return {
    title: `${legalCopy("en", `doc.${document}`)} — ${t("en", "app.name")}`,
    alternates: {
      canonical: `/legal/${document}`,
      languages: {
        en: `/legal/${document}`,
        ru: `/ru/legal/${document}`,
        he: `/he/legal/${document}`,
      },
    },
  };
}

export default async function EnglishLegalPage({
  params,
}: {
  params: Promise<{ document: string }>;
}) {
  const { document } = await params;
  if (!isLegalDocument(document)) {
    notFound();
  }
  return <LegalPage document={document} locale="en" markdown={readLegalMarkdown(document)} />;
}
