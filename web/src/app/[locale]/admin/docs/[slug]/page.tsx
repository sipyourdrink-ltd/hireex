/* MT-48 — /admin/docs/[slug] doc detail page.
 *
 * Two-column layout: sidebar on the left, rendered markdown on the right.
 * The lang toggle in the sidebar switches which markdown track is shown.
 * Locale default: ru when next-intl locale is 'ru', en otherwise. */
"use client";

import { useLocale, useTranslations } from "next-intl";
import { use, useState } from "react";

import { useAdminDoc, useAdminDocsList } from "@/lib/admin-docs";
import { DocsViewer } from "../_components/docs-viewer";
import { DocsSidebar } from "../_components/docs-sidebar";

type Props = { params: Promise<{ slug: string[] }> };

export default function AdminDocsSlugPage({ params }: Props): React.ReactElement {
  const { slug: slugSegments } = use(params);
  const slug = Array.isArray(slugSegments) ? slugSegments.join("/") : slugSegments;

  const locale = useLocale();
  const [lang, setLang] = useState<"en" | "ru">(locale === "ru" ? "ru" : "en");

  const tErr = useTranslations("admin.errors");
  const listQuery = useAdminDocsList();
  const docQuery = useAdminDoc(slug);

  const isLoading = listQuery.isLoading || docQuery.isLoading;
  const isError = listQuery.isError || docQuery.isError;

  if (isLoading) {
    return <p className="text-sm text-muted-foreground">…</p>;
  }
  if (isError || !listQuery.data || !docQuery.data) {
    return <p className="text-sm text-destructive">{tErr("load_failed")}</p>;
  }

  return (
    <div className="flex gap-6">
      <DocsSidebar
        groups={listQuery.data}
        lang={lang}
        onLangChange={setLang}
      />
      <main className="min-w-0 flex-1">
        <DocsViewer
          contentMd={docQuery.data.content_md}
          contentMdRu={docQuery.data.content_md_ru}
          lang={lang}
        />
      </main>
    </div>
  );
}
