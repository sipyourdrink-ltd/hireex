/* MT-48 — collapsible sidebar with search-as-you-type filter.
 *
 * On mobile the entire sidebar collapses into a <details> element.
 * Desktop layout: fixed left panel ~280px wide.
 *
 * The `lang` toggle lives in the sidebar header so it stays in view
 * when the operator scrolls the doc body. */
"use client";

import { useTranslations } from "next-intl";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";

import { cn } from "@/lib/utils";

export type DocItem = {
  slug: string;
  title: string;
  has_ru: boolean;
  group: string;
};

export type DocGroup = {
  group: string;
  items: DocItem[];
};

type Props = {
  groups: DocGroup[];
  lang: "en" | "ru";
  onLangChange: (lang: "en" | "ru") => void;
};

function useActiveSlug(): string {
  const pathname = usePathname() ?? "";
  // Strip locale prefix and extract slug after /admin/docs/
  const m = pathname.match(/\/admin\/docs\/(.+)$/);
  return m ? m[1] : "";
}

export function DocsSidebar({ groups, lang, onLangChange }: Props): React.ReactElement {
  const t = useTranslations("admin.docs");
  const activeSlug = useActiveSlug();
  const [query, setQuery] = useState("");

  const groupLabel = (key: string): string => {
    if (key === "") return t("group_root");
    if (key === "operations") return t("group_operations");
    if (key === "guides") return t("group_guides");
    return key;
  };

  const filteredGroups = query.trim()
    ? groups
        .map((g) => ({
          ...g,
          items: g.items.filter((it) =>
            it.title.toLowerCase().includes(query.toLowerCase()),
          ),
        }))
        .filter((g) => g.items.length > 0)
    : groups;

  const SidebarContent = (
    <div className="flex flex-col gap-4">
      {/* Language toggle */}
      <div className="flex items-center gap-1" role="group" aria-label="Language">
        {(["en", "ru"] as const).map((l) => (
          <button
            key={l}
            type="button"
            onClick={() => onLangChange(l)}
            aria-pressed={lang === l}
            className={cn(
              "rounded px-2 py-0.5 text-xs font-medium transition-colors",
              lang === l
                ? "bg-foreground text-background"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            {t(l === "en" ? "lang_en" : "lang_ru")}
          </button>
        ))}
      </div>

      {/* Search */}
      <input
        type="search"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder={t("search_placeholder")}
        aria-label={t("search_placeholder")}
        className="w-full rounded border border-border bg-background px-3 py-1.5 text-sm outline-none focus:ring-2 focus:ring-foreground/20"
      />

      {/* Doc tree */}
      {filteredGroups.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t("no_results")}</p>
      ) : (
        filteredGroups.map((group) => (
          <div key={group.group || "__root__"}>
            <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              {groupLabel(group.group)}
            </p>
            <ul className="space-y-0.5">
              {group.items.map((item) => (
                <li key={item.slug}>
                  <Link
                    href={`/admin/docs/${item.slug}`}
                    className={cn(
                      "block rounded px-2 py-1 text-sm transition-colors",
                      activeSlug === item.slug
                        ? "bg-foreground/10 font-medium text-foreground"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {item.title}
                    {item.has_ru && (
                      <span className="ml-1 text-[10px] text-muted-foreground/60">
                        RU
                      </span>
                    )}
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        ))
      )}
    </div>
  );

  return (
    <>
      {/* Mobile: collapsible */}
      <details className="mb-4 lg:hidden">
        <summary className="cursor-pointer rounded border border-border px-3 py-2 text-sm font-medium">
          {t("title")}
        </summary>
        <div className="mt-2 rounded border border-border p-3">{SidebarContent}</div>
      </details>

      {/* Desktop: static panel */}
      <aside
        aria-label={t("title")}
        className="hidden w-64 shrink-0 lg:block"
      >
        <div className="sticky top-6">{SidebarContent}</div>
      </aside>
    </>
  );
}
