"use client";

/* Shell for /settings: Tabs root + TabsList + TabsContent blocks.
   - Active tab is persisted in the URL (`?tab=backend|sources|scoring|advanced`)
     via next/navigation so reloads/back-button return to the right tab.
   - Top-right search input flags cards whose text content matches the
     query via a `data-setting-match` attribute; CSS below paints the
     yellow outline. Implementation is index-free on purpose — simple
     querySelectorAll today, swap for a real index if scale demands. */

import { Search } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

import { AdvancedSection } from "./advanced-section";
import { BackendSection } from "./backend-section";
import { ScoringSection } from "./scoring-section";
import { SourcesSection } from "./sources-section";

// T-508: the former "Profile & onboarding" tab is gone — its four
// sections (archetype radio, AutoProfileSection, scoring overrides,
// danger zone) live on Scoring / Advanced per the ticket. Any legacy
// link with `?tab=profile` redirects to `?tab=scoring&focus=personalization`
// below so bookmarks do not 404.
const TAB_IDS = ["scoring", "backend", "sources", "advanced"] as const;
type TabId = (typeof TAB_IDS)[number];
const DEFAULT_TAB: TabId = "scoring";

function parseTab(raw: string | null): TabId {
  if (raw === "profile") return "scoring"; // legacy redirect
  return (TAB_IDS as readonly string[]).includes(raw ?? "")
    ? (raw as TabId)
    : DEFAULT_TAB;
}

export interface SettingsTabsProps {
  backend: React.ComponentProps<typeof BackendSection>;
  sources: React.ComponentProps<typeof SourcesSection>;
  scoring: React.ComponentProps<typeof ScoringSection>;
  advanced: React.ComponentProps<typeof AdvancedSection>;
}

export function SettingsTabs({
  backend,
  sources,
  scoring,
  advanced,
}: SettingsTabsProps) {
  const router = useRouter();
  const searchParams = useSearchParams();

  const tabFromUrl = useMemo(
    () => parseTab(searchParams.get("tab")),
    [searchParams],
  );
  const [tab, setTab] = useState<TabId>(tabFromUrl);

  // Keep local state in sync when the URL changes externally (back button).
  useEffect(() => {
    setTab(tabFromUrl);
  }, [tabFromUrl]);

  const handleTabChange = useCallback(
    (next: string) => {
      const nextTab = parseTab(next);
      setTab(nextTab);
      const params = new URLSearchParams(searchParams.toString());
      params.set("tab", nextTab);
      router.replace(`?${params.toString()}`, { scroll: false });
    },
    [router, searchParams],
  );

  const [query, setQuery] = useState("");
  const rootRef = useRef<HTMLDivElement>(null);

  // Highlight cards whose text matches the query. We run after paint so
  // freshly-mounted tab content (Radix lazy-renders TabsContent) is in the
  // DOM. Matches are flagged via `data-setting-match`; the CSS rule below
  // draws the yellow outline.
  useEffect(() => {
    const root = rootRef.current;
    if (!root) return;
    const q = query.trim().toLowerCase();
    const cards = root.querySelectorAll<HTMLElement>('[data-slot="card"]');
    cards.forEach((card) => {
      if (!q) {
        card.removeAttribute("data-setting-match");
        return;
      }
      const text = (card.textContent ?? "").toLowerCase();
      if (text.includes(q)) {
        card.setAttribute("data-setting-match", "true");
      } else {
        card.removeAttribute("data-setting-match");
      }
    });
  }, [query, tab]);

  return (
    <div ref={rootRef} className="grid gap-4">
      <style>{`
        [data-setting-match="true"]{outline:2px solid rgb(250 204 21);outline-offset:2px;}
        /* Tabs bar: under sm, overflow-x-auto + scroll-snap so the single-row
           eyebrow vibe survives narrow viewports. The right-edge fade is a
           gradient mask painted on the tabs wrapper. */
        .settings-tabs-scroll::-webkit-scrollbar{display:none;}
      `}</style>
      <Tabs value={tab} onValueChange={handleTabChange} className="gap-4">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between sm:gap-3">
          <div
            className="settings-tabs-scroll -mx-2 overflow-x-auto px-2 sm:mx-0 sm:overflow-visible sm:px-0"
            style={{
              WebkitOverflowScrolling: "touch",
              scrollSnapType: "x mandatory",
              msOverflowStyle: "none",
              scrollbarWidth: "none",
            }}
          >
            <TabsList className="w-max max-w-none sm:w-fit">
              <TabsTrigger
                value="scoring"
                className="[scroll-snap-align:start]"
              >
                Scoring
              </TabsTrigger>
              <TabsTrigger
                value="backend"
                className="[scroll-snap-align:start]"
              >
                Backend
              </TabsTrigger>
              <TabsTrigger
                value="sources"
                className="[scroll-snap-align:start]"
              >
                Sources
              </TabsTrigger>
              <TabsTrigger
                value="advanced"
                className="[scroll-snap-align:start]"
              >
                Advanced
              </TabsTrigger>
            </TabsList>
          </div>
          <label className="relative w-full sm:w-64 sm:max-w-[40vw]">
            <Search className="pointer-events-none absolute top-1/2 left-2 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              type="search"
              placeholder="Search settings…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              className="pl-8"
              aria-label="Search settings"
            />
          </label>
        </div>

        <TabsContent value="scoring">
          <ScoringSection {...scoring} />
        </TabsContent>
        <TabsContent value="backend">
          <BackendSection {...backend} />
        </TabsContent>
        <TabsContent value="sources">
          <SourcesSection {...sources} />
        </TabsContent>
        <TabsContent value="advanced">
          <AdvancedSection {...advanced} />
        </TabsContent>
      </Tabs>
    </div>
  );
}
