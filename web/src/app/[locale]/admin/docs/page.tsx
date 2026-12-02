/* MT-48 — /admin/docs index page.
 *
 * Shows the sidebar with the full doc list. Directs the operator to
 * pick a doc from the sidebar; renders nothing in the main pane until
 * a slug is selected (slug pages handle rendering).
 *
 * MT-363: default the lang toggle to ``ru`` when next-intl locale is
 * ``ru`` (mirrors the [slug] page) and route the body copy through the
 * admin.docs.pick_doc message so we stop hard-coding Russian. */
"use client";

import { useLocale, useTranslations } from "next-intl";
import { useState } from "react";

import { useAdminDocsList } from "@/lib/admin-docs";
import { DocsSidebar } from "./_components/docs-sidebar";

export default function AdminDocsIndexPage(): React.ReactElement {
  const t = useTranslations("admin.docs");
  const tErr = useTranslations("admin.errors");
  const locale = useLocale();
  const { data, isLoading, isError } = useAdminDocsList();
  const [lang, setLang] = useState<"en" | "ru">(
    locale === "ru" ? "ru" : "en",
  );

  if (isLoading) {
    return <p className="text-sm text-muted-foreground">…</p>;
  }
  if (isError || !data) {
    return <p className="text-sm text-destructive">{tErr("load_failed")}</p>;
  }

  return (
    <div className="flex gap-6">
      <DocsSidebar groups={data} lang={lang} onLangChange={setLang} />
      <main className="flex-1">
        <p className="text-muted-foreground text-sm">{t("pick_doc")}</p>
      </main>
    </div>
  );
}
