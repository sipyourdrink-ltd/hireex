"use client";

/**
 * Shared client experience state.
 *
 * Server is source of truth (`GET /api/settings.experience_mode`).
 * Standard is a safe render fallback, not a silent override. This module never
 * reads or writes localStorage. Use from client surfaces only (pages, AppShell
 * children installed by ExperienceProvider, Settings, Onboarding, Home).
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { API_BASE } from "@/lib/api-base";
import {
  DEFAULT_EXPERIENCE_MODE,
  isExperienceMode,
  type ExperienceMode,
} from "@/lib/experience";

export type ExperienceSyncStatus = "loading" | "ready" | "error";

export type ExperienceState = {
  mode: ExperienceMode;
  status: ExperienceSyncStatus;
  isLoading: boolean;
  isError: boolean;
  error: boolean;
  setExperienceMode: (mode: ExperienceMode) => Promise<boolean>;
  retry: () => Promise<void>;
};

const FALLBACK_STATE: ExperienceState = {
  mode: DEFAULT_EXPERIENCE_MODE,
  status: "loading",
  isLoading: true,
  isError: false,
  error: false,
  setExperienceMode: async () => false,
  retry: async () => undefined,
};

const ExperienceContext = createContext<ExperienceState | null>(null);

async function responseJson(response: Response): Promise<unknown> {
  try {
    return (await response.json()) as unknown;
  } catch {
    return null;
  }
}

function parseExperienceMode(value: unknown): ExperienceMode | null {
  if (isExperienceMode(value)) {
    return value;
  }
  if (typeof value === "object" && value !== null) {
    return null;
  }
  return null;
}

function extractExperienceMode(body: unknown): ExperienceMode | null {
  if (typeof body !== "object" || body === null) {
    return null;
  }
  return parseExperienceMode((body as { experience_mode?: unknown }).experience_mode);
}

export function ExperienceProvider({ children }: { children: ReactNode }) {
  const [mode, setMode] = useState<ExperienceMode>(DEFAULT_EXPERIENCE_MODE);
  const [status, setStatus] = useState<ExperienceSyncStatus>("loading");
  const [loadToken, setLoadToken] = useState(0);
  const confirmedMode = useRef<ExperienceMode>(DEFAULT_EXPERIENCE_MODE);
  const sequenceRef = useRef(0);
  const inflightRef = useRef(0);

  useEffect(() => {
    const controller = new AbortController();
    const sequence = ++sequenceRef.current;
    fetch(`${API_BASE}/settings`, { cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(`settings responded ${response.status}`);
        }
        return responseJson(response);
      })
      .then((body) => {
        if (controller.signal.aborted || sequenceRef.current !== sequence || inflightRef.current > 0) {
          return;
        }
        const serverMode = extractExperienceMode(body);
        if (!serverMode) {
          throw new Error("settings response has no experience_mode");
        }
        confirmedMode.current = serverMode;
        setMode(serverMode);
        setStatus("ready");
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted || sequenceRef.current !== sequence) {
          return;
        }
        const name = error instanceof Error ? error.name : "";
        if (name === "AbortError") {
          return;
        }
        // Keep last confirmed server value; fallback standard only if none confirmed yet.
        setMode(confirmedMode.current);
        setStatus("error");
      });
    return () => controller.abort();
  }, [loadToken]);

  const setExperienceMode = useCallback(async (next: ExperienceMode) => {
    if (!isExperienceMode(next)) {
      return false;
    }
    inflightRef.current += 1;
    // inflight tracked via ref only
    const sequence = ++sequenceRef.current;
    const previous = confirmedMode.current;
    setMode(next);
    setStatus("loading");
    try {
      const response = await fetch(`${API_BASE}/settings`, {
        method: "PUT",
        cache: "no-store",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ experience_mode: next }),
      });
      const body = await responseJson(response);
      const locked = inflightRef.current > 0;
      if (!response.ok) {
        throw new Error(`settings responded ${response.status}`);
      }
      const serverMode = extractExperienceMode(body);
      if (!serverMode) {
        throw new Error("settings response has no experience_mode");
      }
      if (sequenceRef.current !== sequence && locked) {
        inflightRef.current = Math.max(0, inflightRef.current - 1);
        // inflight tracked via ref only
        return serverMode === next;
      }
      confirmedMode.current = serverMode;
      setMode(serverMode);
      setStatus("ready");
      inflightRef.current = Math.max(0, inflightRef.current - 1);
      // inflight tracked via ref only
      return serverMode === next;
    } catch {
      if (sequenceRef.current === sequence) {
        setMode(previous);
        setStatus("error");
      }
      inflightRef.current = Math.max(0, inflightRef.current - 1);
      // inflight tracked via ref only
      return false;
    }
  }, []);

  const retry = useCallback(async () => {
    setLoadToken((value) => value + 1);
  }, []);

  const value = useMemo<ExperienceState>(
    () => ({
      mode,
      status,
      isLoading: status === "loading",
      isError: status === "error",
      error: status === "error",
      setExperienceMode,
      retry,
    }),
    [mode, status, setExperienceMode, retry],
  );

  return <ExperienceContext.Provider value={value}>{children}</ExperienceContext.Provider>;
}

export function useExperience(): ExperienceState {
  return useContext(ExperienceContext) ?? FALLBACK_STATE;
}
