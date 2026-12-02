/* MT-48 — markdown renderer for the admin docs panel.
 *
 * Uses react-markdown + remark-gfm for GFM tables, task lists, etc.
 * Headings get id anchors via custom components so the TOC can deep-link.
 *
 * MT-972: typography is owned by @tailwindcss/typography (registered in
 * globals.css via `@plugin`). The wrapper carries `prose prose-sm
 * dark:prose-invert prose-headings:font-display`; brand-tone overrides
 * (terracotta anchors, peach code background, terracotta blockquote
 * border) live in globals.css under `@layer base`. The earlier
 * per-element `components` map (MT-959) is gone — the only remaining
 * customisation is heading-id slugification for TOC anchors. */
"use client";

import { useTranslations } from "next-intl";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

type Props = {
  contentMd: string;
  contentMdRu: string | null;
  lang: "en" | "ru";
};

function slugifyHeading(text: string): string {
  return text.toLowerCase().replace(/[^\w\s-]/g, "").replace(/\s+/g, "-");
}

function HeadingWithId({
  level,
  children,
}: {
  level: 1 | 2 | 3;
  children: React.ReactNode;
}): React.ReactElement {
  const id = slugifyHeading(String(children));
  const Tag = `h${level}` as "h1" | "h2" | "h3";
  return (
    <Tag id={id} className="scroll-mt-20">
      {children}
    </Tag>
  );
}

export function DocsViewer({
  contentMd,
  contentMdRu,
  lang,
}: Props): React.ReactElement {
  const tDocs = useTranslations("admin.docs");
  const showRu = lang === "ru" && contentMdRu != null;
  const content = showRu ? contentMdRu! : contentMd;
  const showFallbackBanner = lang === "ru" && contentMdRu == null;

  return (
    <article className="min-w-0">
      {showFallbackBanner && (
        <div
          role="status"
          className="mb-4 rounded border border-yellow-300 bg-yellow-50 px-4 py-2 text-sm text-yellow-800 dark:border-yellow-700 dark:bg-yellow-950 dark:text-yellow-300"
        >
          {tDocs("translation_pending")}
        </div>
      )}
      <div className="prose prose-sm dark:prose-invert prose-headings:font-display max-w-none">
        <ReactMarkdown
          remarkPlugins={[remarkGfm]}
          components={{
            h1: ({ children }) => <HeadingWithId level={1}>{children}</HeadingWithId>,
            h2: ({ children }) => <HeadingWithId level={2}>{children}</HeadingWithId>,
            h3: ({ children }) => <HeadingWithId level={3}>{children}</HeadingWithId>,
          }}
        >
          {content}
        </ReactMarkdown>
      </div>
    </article>
  );
}
