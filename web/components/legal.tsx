import legalMessages from "@/messages/lanes/legal.json";
import { ArrowLeft, List } from "lucide-react";
import Link from "next/link";
import { localePath, type Locale } from "@/i18n";

export const LEGAL_DOCUMENTS = ["privacy", "terms", "demo"] as const;

export type LegalDocument = (typeof LEGAL_DOCUMENTS)[number];

export function isLegalDocument(value: string): value is LegalDocument {
  return (LEGAL_DOCUMENTS as readonly string[]).includes(value);
}

export type LegalBlock =
  | { kind: "heading"; level: 2 | 3; id: string; text: string }
  | { kind: "paragraph"; text: string }
  | { kind: "list"; items: string[] };

export type LegalContent = {
  title: string;
  blocks: LegalBlock[];
};

function slugify(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

/**
 * Minimal markdown reader for the legal drafts: one `#` title, `##`/`###`
 * sections, `-` lists, and paragraphs. Anything richer than that is treated
 * as plain text on purpose, so the legal text can never smuggle in markup.
 */
export function parseLegalMarkdown(markdown: string): LegalContent {
  const lines = markdown.replace(/\r\n/g, "\n").split("\n");
  let title = "";
  const blocks: LegalBlock[] = [];
  let paragraph: string[] = [];
  let list: string[] = [];

  const flushParagraph = () => {
    if (paragraph.length > 0) {
      blocks.push({ kind: "paragraph", text: paragraph.join(" ") });
      paragraph = [];
    }
  };
  const flushList = () => {
    if (list.length > 0) {
      blocks.push({ kind: "list", items: list });
      list = [];
    }
  };
  const flush = () => {
    flushParagraph();
    flushList();
  };

  for (const raw of lines) {
    const line = raw.trim();
    if (line === "") {
      flush();
      continue;
    }
    if (line.startsWith("### ")) {
      flush();
      const text = line.slice(4).trim();
      blocks.push({ kind: "heading", level: 3, id: slugify(text), text });
      continue;
    }
    if (line.startsWith("## ")) {
      flush();
      const text = line.slice(3).trim();
      blocks.push({ kind: "heading", level: 2, id: slugify(text), text });
      continue;
    }
    if (line.startsWith("# ")) {
      flush();
      title = line.slice(2).trim();
      continue;
    }
    if (line.startsWith("- ")) {
      flushParagraph();
      list.push(line.slice(2).trim());
      continue;
    }
    flushList();
    paragraph.push(line);
  }
  flush();

  return { title, blocks };
}

type LegalCopy = (typeof legalMessages)["en"];
type LegalKey = keyof LegalCopy;

function copyFor(locale: Locale): LegalCopy {
  return legalMessages[locale] ?? legalMessages.en;
}

export function legalCopy(locale: Locale, key: LegalKey): string {
  return copyFor(locale)[key] ?? legalMessages.en[key];
}

export type LegalPageProps = {
  document: LegalDocument;
  locale: Locale;
  markdown: string;
};

export default function LegalPage({ document, locale, markdown }: LegalPageProps) {
  const { title, blocks } = parseLegalMarkdown(markdown);
  const headingId = `${document}-heading`;
  const authoritative = legalCopy(locale, "authoritative");

  return (
    <main className="shell-main">
      <article
        className="shell-page legal-page mx-auto w-full max-w-[72ch]"
        aria-labelledby={headingId}
        lang="en"
        dir="ltr"
      >
        <header>
          <Link href={localePath(locale, "/")} className="legal-return">
            <ArrowLeft className="size-4" aria-hidden /> Hireex
          </Link>
          <h1 id={headingId} className="text-balance">
            {title || legalCopy(locale, `doc.${document}` as const)}
          </h1>
          <p className="shell-lede text-sm">{legalCopy(locale, "updated")}</p>
          {authoritative !== "" ? (
            <p className="shell-lede text-sm" lang={locale} dir={locale === "he" ? "rtl" : "ltr"}>
              {authoritative}
            </p>
          ) : null}
        </header>
        {blocks.some((block) => block.kind === "heading" && block.level === 2) && (
          <details className="hx-disclosure legal-contents">
            <summary lang={locale} dir={locale === "he" ? "rtl" : "ltr"}>
              <List className="size-4" aria-hidden /> {legalCopy(locale, "contents")}
            </summary>
            <nav aria-label={legalCopy(locale, "contents")}>
              {blocks.map((block, index) => block.kind === "heading" && block.level === 2 ? (
                <a href={`#${block.id}`} key={index}>{block.text}</a>
              ) : null)}
            </nav>
          </details>
        )}
        {blocks.map((block, index) => {
          if (block.kind === "heading") {
            return block.level === 2 ? (
              <h2 key={`${block.id}-${index}`} id={block.id} className="mt-6 text-xl font-semibold">
                {block.text}
              </h2>
            ) : (
              <h3 key={`${block.id}-${index}`} id={block.id} className="mt-4 text-lg font-medium">
                {block.text}
              </h3>
            );
          }
          if (block.kind === "list") {
            return (
              <ul key={`list-${index}`} className="list-disc space-y-1 ps-5 leading-relaxed">
                {block.items.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            );
          }
          return (
            <p key={`p-${index}`} className="leading-relaxed">
              {block.text}
            </p>
          );
        })}
      </article>
    </main>
  );
}
