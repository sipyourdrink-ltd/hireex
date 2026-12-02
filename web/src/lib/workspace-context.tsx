"use client";

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";

import {
  DEFAULT_LOCAL_MODEL_BASE_URL,
  loadSavedLocalModelConfig,
  persistLocalModelConfigLocally,
} from "@/lib/local-model-client";
import type { LocalModelConfig, UserAction } from "@/lib/types";

export type ThemeMode = "light" | "dark";
export type DensityMode = "comfortable" | "compact";

export interface PostingsFilterState {
  q: string;
  source: string;
  workType: string;
  status: string;
  minScore: string;
  postedDays: string;
  sort: "fit" | "newest";
  page: number;
  selectedId: number | null;
}

export interface UndoItem {
  id: string;
  message: string;
  onUndo: () => void;
}

export interface LocalJobOverride {
  user_action?: UserAction | null;
  user_action_reason?: string | null;
  is_archived?: boolean;
  disagreed?: boolean;
  disagreement_note?: string;
}

interface WorkspaceContextValue {
  theme: ThemeMode;
  setTheme: (next: ThemeMode) => void;
  toggleTheme: () => void;
  density: DensityMode;
  setDensity: (next: DensityMode) => void;
  hideScores: boolean;
  setHideScores: (hide: boolean) => void;
  filters: PostingsFilterState;
  setFilters: React.Dispatch<React.SetStateAction<PostingsFilterState>>;
  lastVisitIso: string;
  markVisitedNow: () => void;
  localModel: LocalModelConfig;
  setLocalModel: (next: LocalModelConfig) => void;
  aiKeyConfigured: boolean;
  setAiKeyConfigured: (v: boolean) => void;
  tavilyOptedIn: boolean;
  setTavilyOptedIn: (v: boolean) => void;
  tavilyKeyConfigured: boolean;
  setTavilyKeyConfigured: (v: boolean) => void;
  followedCompanies: string[];
  setFollowedCompanies: (list: string[]) => void;
  keywords: string[];
  setKeywords: (list: string[]) => void;
  enabledSources: Record<string, boolean>;
  setEnabledSources: (map: Record<string, boolean>) => void;
  jobOverrides: Record<number, LocalJobOverride>;
  updateJobOverride: (id: number, patch: LocalJobOverride) => void;
  replaceJobOverrides: (next: Record<number, LocalJobOverride>) => void;
  undoBanner: UndoItem | null;
  showUndo: (message: string, onUndo: () => void) => void;
  dismissUndo: () => void;
  clearAllLocalData: () => void;
  aiConfigured: boolean;
}

const DEFAULT_FILTERS: PostingsFilterState = {
  q: "",
  source: "all",
  workType: "all",
  status: "all",
  minScore: "0",
  postedDays: "all",
  sort: "fit",
  page: 1,
  selectedId: null,
};

const PREFS_KEY = "hireex.ui.prefs.v1";
const FILTERS_KEY = "hireex.ui.filters.v1";
const OVERRIDES_KEY = "hireex.ui.job_overrides.v1";
const LAST_VISIT_KEY = "hireex.ui.last_visit.v1";

const WorkspaceContext = createContext<WorkspaceContextValue | null>(null);

export function WorkspaceProvider({ children }: { children: React.ReactNode }) {
  const [theme, setThemeState] = useState<ThemeMode>("light");
  const [density, setDensityState] = useState<DensityMode>("comfortable");
  const [hideScores, setHideScoresState] = useState(false);
  const [filters, setFilters] = useState<PostingsFilterState>(DEFAULT_FILTERS);
  const [lastVisitIso, setLastVisitIso] = useState("2026-12-01T18:00:00Z");
  const [localModel, setLocalModelState] = useState<LocalModelConfig>({
    enabled: false,
    base_url: DEFAULT_LOCAL_MODEL_BASE_URL,
    model: "",
  });
  const [aiKeyConfigured, setAiKeyConfiguredState] = useState(false);
  const [tavilyOptedIn, setTavilyOptedInState] = useState(false);
  const [tavilyKeyConfigured, setTavilyKeyConfiguredState] = useState(false);
  const [followedCompanies, setFollowedCompaniesState] = useState<string[]>([
    "Kestrel Labs",
    "Bramble Systems",
  ]);
  const [keywords, setKeywordsState] = useState<string[]>([
    "Python",
    "FastAPI",
    "TypeScript",
  ]);
  const [enabledSources, setEnabledSourcesState] = useState<
    Record<string, boolean>
  >({
    remoteok: true,
    wwr: true,
    greenhouse: true,
    lever: false,
    ashby: false,
    techcrunch: true,
  });
  const [jobOverrides, setJobOverrides] = useState<
    Record<number, LocalJobOverride>
  >({});
  const [undoBanner, setUndoBanner] = useState<UndoItem | null>(null);

  // Hydrate persisted client preferences once on mount (async microtask keeps SSR/CSR hydration clean).
  useEffect(() => {
    let active = true;
    void Promise.resolve().then(() => {
      if (!active) return;
      try {
        const savedPrefs = window.localStorage.getItem(PREFS_KEY);
        if (savedPrefs) {
          const parsed = JSON.parse(savedPrefs) as Record<string, unknown>;
          if (parsed.theme === "dark" || parsed.theme === "light") {
            setThemeState(parsed.theme);
          }
          if (parsed.density === "compact" || parsed.density === "comfortable") {
            setDensityState(parsed.density);
          }
          if (typeof parsed.hideScores === "boolean") {
            setHideScoresState(parsed.hideScores);
          }
          if (typeof parsed.aiKeyConfigured === "boolean") {
            setAiKeyConfiguredState(parsed.aiKeyConfigured);
          }
          if (typeof parsed.tavilyOptedIn === "boolean") {
            setTavilyOptedInState(parsed.tavilyOptedIn);
          }
          if (typeof parsed.tavilyKeyConfigured === "boolean") {
            setTavilyKeyConfiguredState(parsed.tavilyKeyConfigured);
          }
          if (Array.isArray(parsed.followedCompanies)) {
            setFollowedCompaniesState(parsed.followedCompanies.map(String));
          }
          if (Array.isArray(parsed.keywords)) {
            setKeywordsState(parsed.keywords.map(String));
          }
          if (
            parsed.enabledSources &&
            typeof parsed.enabledSources === "object"
          ) {
            setEnabledSourcesState(
              parsed.enabledSources as Record<string, boolean>,
            );
          }
        }
        const savedFilters = window.sessionStorage.getItem(FILTERS_KEY);
        if (savedFilters) {
          setFilters({
            ...DEFAULT_FILTERS,
            ...(JSON.parse(savedFilters) as Partial<PostingsFilterState>),
          });
        }
        const savedOverrides = window.localStorage.getItem(OVERRIDES_KEY);
        if (savedOverrides) {
          setJobOverrides(
            JSON.parse(savedOverrides) as Record<number, LocalJobOverride>,
          );
        }
        const savedVisit = window.localStorage.getItem(LAST_VISIT_KEY);
        if (savedVisit) {
          setLastVisitIso(savedVisit);
        }
        setLocalModelState(loadSavedLocalModelConfig());
      } catch {
        // Ignore storage errors in restricted browsing modes.
      }
    });
    return () => {
      active = false;
    };
  }, []);

  // Apply theme class and density attribute to documentElement.
  useEffect(() => {
    const root = document.documentElement;
    root.classList.toggle("dark", theme === "dark");
    root.setAttribute("data-density", density);
  }, [theme, density]);

  // Sync data-motion with the OS reduced-motion preference so motion stays off when requested.
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
      return;
    }
    const query = window.matchMedia("(prefers-reduced-motion: reduce)");
    const syncMotion = () => {
      document.documentElement.setAttribute(
        "data-motion",
        query.matches ? "reduced" : "normal",
      );
    };
    syncMotion();
    if (typeof query.addEventListener === "function") {
      query.addEventListener("change", syncMotion);
      return () => query.removeEventListener("change", syncMotion);
    }
    return undefined;
  }, []);

  // Persist prefs whenever they change.
  useEffect(() => {
    try {
      window.localStorage.setItem(
        PREFS_KEY,
        JSON.stringify({
          theme,
          density,
          hideScores,
          aiKeyConfigured,
          tavilyOptedIn,
          tavilyKeyConfigured,
          followedCompanies,
          keywords,
          enabledSources,
        }),
      );
    } catch {
      // Ignore storage quota errors.
    }
  }, [
    theme,
    density,
    hideScores,
    aiKeyConfigured,
    tavilyOptedIn,
    tavilyKeyConfigured,
    followedCompanies,
    keywords,
    enabledSources,
  ]);

  useEffect(() => {
    try {
      window.sessionStorage.setItem(FILTERS_KEY, JSON.stringify(filters));
    } catch {
      // Ignore storage errors.
    }
  }, [filters]);

  useEffect(() => {
    try {
      window.localStorage.setItem(OVERRIDES_KEY, JSON.stringify(jobOverrides));
    } catch {
      // Ignore storage errors.
    }
  }, [jobOverrides]);

  const setTheme = useCallback((next: ThemeMode) => setThemeState(next), []);
  const toggleTheme = useCallback(
    () => setThemeState((prev) => (prev === "dark" ? "light" : "dark")),
    [],
  );
  const setDensity = useCallback(
    (next: DensityMode) => setDensityState(next),
    [],
  );
  const setHideScores = useCallback(
    (hide: boolean) => setHideScoresState(hide),
    [],
  );
  const setLocalModel = useCallback((next: LocalModelConfig) => {
    setLocalModelState(next);
    persistLocalModelConfigLocally(next);
  }, []);
  const setAiKeyConfigured = useCallback(
    (v: boolean) => setAiKeyConfiguredState(v),
    [],
  );
  const setTavilyOptedIn = useCallback(
    (v: boolean) => setTavilyOptedInState(v),
    [],
  );
  const setTavilyKeyConfigured = useCallback(
    (v: boolean) => setTavilyKeyConfiguredState(v),
    [],
  );
  const setFollowedCompanies = useCallback(
    (list: string[]) => setFollowedCompaniesState(list),
    [],
  );
  const setKeywords = useCallback(
    (list: string[]) => setKeywordsState(list),
    [],
  );
  const setEnabledSources = useCallback(
    (map: Record<string, boolean>) => setEnabledSourcesState(map),
    [],
  );

  const markVisitedNow = useCallback(() => {
    const now = new Date().toISOString();
    setLastVisitIso(now);
    try {
      window.localStorage.setItem(LAST_VISIT_KEY, now);
    } catch {
      // Ignore.
    }
  }, []);

  const updateJobOverride = useCallback(
    (id: number, patch: LocalJobOverride) => {
      setJobOverrides((prev) => ({
        ...prev,
        [id]: { ...(prev[id] ?? {}), ...patch },
      }));
    },
    [],
  );

  const replaceJobOverrides = useCallback(
    (next: Record<number, LocalJobOverride>) => {
      setJobOverrides(next);
    },
    [],
  );

  const showUndo = useCallback((message: string, onUndo: () => void) => {
    setUndoBanner({
      id: `${Date.now()}`,
      message,
      onUndo,
    });
  }, []);

  const dismissUndo = useCallback(() => setUndoBanner(null), []);

  const clearAllLocalData = useCallback(() => {
    setJobOverrides({});
    setFilters(DEFAULT_FILTERS);
    setFollowedCompaniesState([]);
    setKeywordsState([]);
    setAiKeyConfiguredState(false);
    setTavilyOptedInState(false);
    setTavilyKeyConfiguredState(false);
    const resetModel: LocalModelConfig = {
      enabled: false,
      base_url: DEFAULT_LOCAL_MODEL_BASE_URL,
      model: "",
    };
    setLocalModelState(resetModel);
    persistLocalModelConfigLocally(resetModel);
    try {
      window.localStorage.removeItem(PREFS_KEY);
      window.localStorage.removeItem(OVERRIDES_KEY);
      window.sessionStorage.removeItem(FILTERS_KEY);
    } catch {
      // Ignore.
    }
  }, []);

  const aiConfigured =
    aiKeyConfigured || (localModel.enabled && Boolean(localModel.model));

  const value = useMemo<WorkspaceContextValue>(
    () => ({
      theme,
      setTheme,
      toggleTheme,
      density,
      setDensity,
      hideScores,
      setHideScores,
      filters,
      setFilters,
      lastVisitIso,
      markVisitedNow,
      localModel,
      setLocalModel,
      aiKeyConfigured,
      setAiKeyConfigured,
      tavilyOptedIn,
      setTavilyOptedIn,
      tavilyKeyConfigured,
      setTavilyKeyConfigured,
      followedCompanies,
      setFollowedCompanies,
      keywords,
      setKeywords,
      enabledSources,
      setEnabledSources,
      jobOverrides,
      updateJobOverride,
      replaceJobOverrides,
      undoBanner,
      showUndo,
      dismissUndo,
      clearAllLocalData,
      aiConfigured,
    }),
    [
      theme,
      setTheme,
      toggleTheme,
      density,
      setDensity,
      hideScores,
      setHideScores,
      filters,
      lastVisitIso,
      markVisitedNow,
      localModel,
      setLocalModel,
      aiKeyConfigured,
      setAiKeyConfigured,
      tavilyOptedIn,
      setTavilyOptedIn,
      tavilyKeyConfigured,
      setTavilyKeyConfigured,
      followedCompanies,
      setFollowedCompanies,
      keywords,
      setKeywords,
      enabledSources,
      setEnabledSources,
      jobOverrides,
      updateJobOverride,
      replaceJobOverrides,
      undoBanner,
      showUndo,
      dismissUndo,
      clearAllLocalData,
      aiConfigured,
    ],
  );

  return (
    <WorkspaceContext.Provider value={value}>
      {children}
    </WorkspaceContext.Provider>
  );
}

export function useWorkspace(): WorkspaceContextValue {
  const ctx = useContext(WorkspaceContext);
  if (!ctx) {
    throw new Error("useWorkspace must be used within WorkspaceProvider");
  }
  return ctx;
}
