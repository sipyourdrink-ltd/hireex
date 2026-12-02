/**
 * Dedicated client module for local-model configuration and probing (UI Rules §4).
 *
 * Integration point: once the backend local-model endpoints land
 * (`/settings/local-model`, `/settings/local-model/models`,
 * `/settings/local-model/test`), this module routes through them directly.
 * Until those routes respond 2xx, `testLocalModelConnection` also supports
 * direct Ollama-compatible probing (`/api/tags`) when explicitly invoked or
 * returns a clear, calm diagnostic message.
 */

import type {
  LocalModelConfig,
  LocalModelConnectionResult,
  LocalModelItem,
} from "@/lib/types";

export const DEFAULT_LOCAL_MODEL_BASE_URL = "http://localhost:11434";

export type FetchLike = (
  input: string,
  init?: RequestInit,
) => Promise<Response>;

const STORAGE_KEY = "hireex.local_model.config.v1";

export function normalizeLocalModelBaseUrl(raw: string): string {
  const trimmed = (raw || "").trim().replace(/\/+$/, "");
  if (!trimmed) {
    return DEFAULT_LOCAL_MODEL_BASE_URL;
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new Error(
      "Enter a valid URL such as http://localhost:11434 (including http:// or https://).",
    );
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error("Local model base URL must start with http:// or https://.");
  }
  return parsed.toString().replace(/\/+$/, "");
}

export function loadSavedLocalModelConfig(): LocalModelConfig {
  if (typeof window === "undefined") {
    return {
      enabled: false,
      base_url: DEFAULT_LOCAL_MODEL_BASE_URL,
      model: "",
    };
  }
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) {
      return {
        enabled: false,
        base_url: DEFAULT_LOCAL_MODEL_BASE_URL,
        model: "",
      };
    }
    const parsed = JSON.parse(raw) as Partial<LocalModelConfig>;
    return {
      enabled: Boolean(parsed.enabled),
      base_url: parsed.base_url || DEFAULT_LOCAL_MODEL_BASE_URL,
      model: parsed.model || "",
    };
  } catch {
    return {
      enabled: false,
      base_url: DEFAULT_LOCAL_MODEL_BASE_URL,
      model: "",
    };
  }
}

export function persistLocalModelConfigLocally(config: LocalModelConfig): void {
  if (typeof window === "undefined") {
    return;
  }
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify(config));
}

function parseModelsPayload(payload: unknown): LocalModelItem[] {
  if (!payload || typeof payload !== "object") {
    return [];
  }
  const obj = payload as Record<string, unknown>;
  // Supports backend `{ models: [...] }`, Ollama `{ models: [{ name, size }] }`,
  // and OpenAI-compatible `{ data: [{ id }] }`.
  const list = Array.isArray(obj.models)
    ? obj.models
    : Array.isArray(obj.data)
      ? obj.data
      : [];
  const items: LocalModelItem[] = [];
  for (const entry of list) {
    if (typeof entry === "string" && entry.trim()) {
      items.push({ name: entry.trim() });
    } else if (entry && typeof entry === "object") {
      const rec = entry as Record<string, unknown>;
      const name = String(rec.name ?? rec.id ?? "").trim();
      if (name) {
        const sizeBytes = typeof rec.size === "number" ? rec.size : undefined;
        const sizeLabel =
          typeof rec.size_label === "string"
            ? rec.size_label
            : sizeBytes
              ? `${(sizeBytes / (1024 * 1024 * 1024)).toFixed(1)} GB`
              : undefined;
        items.push({ name, size_label: sizeLabel });
      }
    }
  }
  return items;
}

export async function listLocalModels(
  baseUrl: string,
  options?: { apiBase?: string; fetcher?: FetchLike },
): Promise<LocalModelItem[]> {
  const normalized = normalizeLocalModelBaseUrl(baseUrl);
  const fetcher = options?.fetcher ?? fetch;
  const apiBase = (
    options?.apiBase ??
    process.env.NEXT_PUBLIC_API_BASE ??
    "http://localhost:8000"
  ).replace(/\/+$/, "");

  const backendUrl = `${apiBase}/settings/local-model/models?base_url=${encodeURIComponent(normalized)}`;
  try {
    const resp = await fetcher(backendUrl, {
      method: "GET",
      credentials: "include",
    });
    if (resp.ok) {
      return parseModelsPayload(await resp.json());
    }
  } catch {
    // Fall through to direct local probe below.
  }

  const directResp = await fetcher(`${normalized}/api/tags`, { method: "GET" });
  if (!directResp.ok) {
    throw new Error(
      `Could not list models from ${normalized} (status ${directResp.status}). Check that your local model server is running.`,
    );
  }
  return parseModelsPayload(await directResp.json());
}

export async function testLocalModelConnection(
  baseUrl: string,
  model?: string,
  options?: { apiBase?: string; fetcher?: FetchLike },
): Promise<LocalModelConnectionResult> {
  let normalized: string;
  try {
    normalized = normalizeLocalModelBaseUrl(baseUrl);
  } catch (err) {
    return {
      ok: false,
      message: err instanceof Error ? err.message : "Invalid base URL.",
      models: [],
    };
  }

  const fetcher = options?.fetcher ?? fetch;
  const apiBase = (
    options?.apiBase ??
    process.env.NEXT_PUBLIC_API_BASE ??
    "http://localhost:8000"
  ).replace(/\/+$/, "");
  const started = Date.now();

  try {
    const resp = await fetcher(`${apiBase}/settings/local-model/test`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ base_url: normalized, model: model || null }),
    });
    if (resp.ok) {
      const data = (await resp.json()) as Record<string, unknown>;
      const models = parseModelsPayload(data);
      const ok = data.ok !== false;
      const msg =
        typeof data.message === "string"
          ? data.message
          : ok
            ? `Connected to ${normalized}. Found ${models.length} model(s).`
            : `Could not reach ${normalized}.`;
      return {
        ok,
        message: msg,
        models,
        latency_ms: Date.now() - started,
      };
    }
  } catch {
    // Fall through to direct local check.
  }

  try {
    const direct = await fetcher(`${normalized}/api/tags`, { method: "GET" });
    if (!direct.ok) {
      return {
        ok: false,
        message: `Local server responded with status ${direct.status}. Confirm it is running at ${normalized}.`,
        models: [],
        latency_ms: Date.now() - started,
      };
    }
    const models = parseModelsPayload(await direct.json());
    const hasRequested =
      !model || models.some((m) => m.name === model);
    if (!hasRequested) {
      return {
        ok: false,
        message: `Server at ${normalized} is reachable, but model "${model}" is not installed yet.`,
        models,
        latency_ms: Date.now() - started,
      };
    }
    return {
      ok: true,
      message: `Connected to ${normalized}. ${models.length} model(s) ready.`,
      models,
      latency_ms: Date.now() - started,
    };
  } catch {
    return {
      ok: false,
      message: `Could not connect to ${normalized}. Start your local model server (for example Ollama) and test again.`,
      models: [],
      latency_ms: Date.now() - started,
    };
  }
}

export async function saveLocalModelConfig(
  config: LocalModelConfig,
  options?: { apiBase?: string; fetcher?: FetchLike },
): Promise<LocalModelConfig> {
  const normalized: LocalModelConfig = {
    enabled: Boolean(config.enabled),
    base_url: normalizeLocalModelBaseUrl(config.base_url),
    model: (config.model || "").trim(),
  };
  persistLocalModelConfigLocally(normalized);

  const fetcher = options?.fetcher ?? fetch;
  const apiBase = (
    options?.apiBase ??
    process.env.NEXT_PUBLIC_API_BASE ??
    "http://localhost:8000"
  ).replace(/\/+$/, "");

  try {
    await fetcher(`${apiBase}/settings/local-model`, {
      method: "PUT",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(normalized),
    });
  } catch {
    // Saved locally even when backend local-model route is not yet mounted.
  }
  return normalized;
}
