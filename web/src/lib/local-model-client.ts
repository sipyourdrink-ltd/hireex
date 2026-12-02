/**
 * Dedicated client module for local-model status, connection testing, and LLM settings.
 *
 * Backend contract:
 * - `GET /api/local-models/status` (no body) ->
 *     `{ mode: "local"|"own_key"|"none", available, base_url, model, reachable, message }`
 * - `POST /api/local-models/test` with `{ base_url: str|null, model: str|null }` ->
 *     `{ ok, message, models: [str] }` (422 `invalid_base_url`, 403 during impersonation)
 * - `GET /settings/llm` & `PUT /settings/llm` ->
 *     `{ mode: "local"|"own_key"|"none", local: { base_url, model }, own_key: { key_set } }`
 *     (any API key is write-only and never stored in browser storage).
 *
 * When the backend is unreachable or returns 404/503, every function falls back
 * cleanly to a calm no-AI state without throwing unhandled errors.
 */

import type {
  LlmMode,
  LlmSettings,
  LlmSettingsUpdate,
  LocalModelConfig,
  LocalModelConnectionResult,
  LocalModelItem,
  LocalModelStatus,
} from "@/lib/types";

export const DEFAULT_LOCAL_MODEL_BASE_URL = "http://localhost:11434";

export type FetchLike = (
  input: string,
  init?: RequestInit,
) => Promise<Response>;

export interface LocalModelClientOptions {
  apiBase?: string;
  fetcher?: FetchLike;
}

const STORAGE_KEY = "hireex.local_model.config.v1";

function resolveApiBase(options?: LocalModelClientOptions): string {
  if (options?.apiBase !== undefined) {
    return options.apiBase.replace(/\/+$/, "");
  }
  const configured = process.env.NEXT_PUBLIC_API_BASE;
  if (configured !== undefined && configured !== "") {
    return configured.replace(/\/+$/, "");
  }
  if (typeof window !== "undefined" && window.location) {
    const { hostname, port, origin } = window.location;
    if ((hostname === "localhost" || hostname === "127.0.0.1") && port === "3000") {
      return "http://localhost:8000";
    }
    if (origin && origin !== "null") {
      return "";
    }
  }
  return "http://localhost:8000";
}

function coerceLlmMode(raw: unknown): LlmMode {
  if (raw === "local" || raw === "own_key" || raw === "none") {
    return raw;
  }
  return "none";
}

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
  // Supports backend `{ models: [str] }`, Ollama `{ models: [{ name, size }] }`,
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

async function readErrorPayload(
  resp: Response,
): Promise<{ code?: string; message?: string }> {
  try {
    const data = (await resp.json()) as Record<string, unknown>;
    const detail = data.detail;
    if (typeof detail === "string") {
      return {
        code: detail === "invalid_base_url" ? "invalid_base_url" : undefined,
        message: detail,
      };
    }
    if (detail && typeof detail === "object") {
      const rec = detail as Record<string, unknown>;
      return {
        code: typeof rec.code === "string" ? rec.code : undefined,
        message:
          typeof rec.message === "string"
            ? rec.message
            : typeof rec.code === "string"
              ? rec.code
              : undefined,
      };
    }
    return {
      code: typeof data.code === "string" ? data.code : undefined,
      message: typeof data.message === "string" ? data.message : undefined,
    };
  } catch {
    return {};
  }
}

export async function getLocalModelStatus(
  options?: LocalModelClientOptions,
): Promise<LocalModelStatus> {
  const fetcher = options?.fetcher ?? fetch;
  const apiBase = resolveApiBase(options);

  try {
    const resp = await fetcher(`${apiBase}/api/local-models/status`, {
      method: "GET",
      credentials: "include",
    });
    if (resp.ok) {
      const data = (await resp.json()) as Record<string, unknown>;
      return {
        mode: coerceLlmMode(data.mode),
        available: Boolean(data.available),
        base_url: typeof data.base_url === "string" ? data.base_url : null,
        model: typeof data.model === "string" ? data.model : null,
        reachable: typeof data.reachable === "boolean" ? data.reachable : null,
        message:
          typeof data.message === "string"
            ? data.message
            : "Local model status loaded.",
      };
    }
  } catch {
    // Fall through to calm no-AI fallback below.
  }

  return {
    mode: "none",
    available: false,
    base_url: null,
    model: null,
    reachable: null,
    message:
      "No AI model is configured or the backend is offline. You can browse postings without AI or configure a local model.",
  };
}

export async function testLocalModelConnection(
  baseUrl?: string | null,
  model?: string | null,
  options?: LocalModelClientOptions,
): Promise<LocalModelConnectionResult> {
  let normalized: string | null = null;
  if (typeof baseUrl === "string" && baseUrl.trim() !== "") {
    try {
      normalized = normalizeLocalModelBaseUrl(baseUrl);
    } catch (err) {
      return {
        ok: false,
        message: err instanceof Error ? err.message : "Invalid base URL.",
        models: [],
        error_code: "invalid_base_url",
      };
    }
  }

  const normalizedModel =
    typeof model === "string" && model.trim() !== "" ? model.trim() : null;

  const fetcher = options?.fetcher ?? fetch;
  const apiBase = resolveApiBase(options);
  const started = Date.now();

  try {
    const resp = await fetcher(`${apiBase}/api/local-models/test`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ base_url: normalized, model: normalizedModel }),
    });

    if (resp.ok) {
      const data = (await resp.json()) as Record<string, unknown>;
      const models = parseModelsPayload(data);
      const ok = Boolean(data.ok);
      const msg =
        typeof data.message === "string"
          ? data.message
          : ok
            ? `Connected${normalized ? ` to ${normalized}` : ""}. Found ${models.length} model(s).`
            : `Could not reach ${normalized ?? "the saved local model server"}.`;
      return {
        ok,
        message: msg,
        models,
        latency_ms: Date.now() - started,
        status: resp.status,
      };
    }

    if (resp.status === 422) {
      const err = await readErrorPayload(resp);
      const code = err.code ?? "invalid_base_url";
      const message =
        err.message && err.message !== "invalid_base_url"
          ? err.message
          : "Invalid local model base URL. Enter an http:// or https:// address.";
      return {
        ok: false,
        message,
        models: [],
        latency_ms: Date.now() - started,
        error_code: code,
        status: 422,
      };
    }

    if (resp.status === 403) {
      const err = await readErrorPayload(resp);
      return {
        ok: false,
        message:
          err.message ||
          "Testing local model connections is disabled while impersonating another user.",
        models: [],
        latency_ms: Date.now() - started,
        error_code: err.code ?? "impersonation_forbidden",
        status: 403,
      };
    }
  } catch {
    // Fall through to direct local check / calm offline fallback below.
  }

  if (!normalized) {
    return {
      ok: false,
      message:
        "Could not reach the Hireex backend to test the saved local model. Check that the API is running or enter a base URL.",
      models: [],
      latency_ms: Date.now() - started,
    };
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
      !normalizedModel || models.some((m) => m.name === normalizedModel);
    if (!hasRequested) {
      return {
        ok: false,
        message: `Server at ${normalized} is reachable, but model "${normalizedModel}" is not installed yet.`,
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

export async function listLocalModels(
  baseUrl?: string | null,
  options?: LocalModelClientOptions,
): Promise<LocalModelItem[]> {
  const result = await testLocalModelConnection(baseUrl ?? null, null, options);
  if (!result.ok && result.models.length === 0) {
    throw new Error(result.message);
  }
  return result.models;
}

function parseLlmSettingsPayload(payload: unknown): LlmSettings {
  const obj =
    payload && typeof payload === "object"
      ? (payload as Record<string, unknown>)
      : {};
  const localObj =
    obj.local && typeof obj.local === "object"
      ? (obj.local as Record<string, unknown>)
      : {};
  const ownKeyObj =
    obj.own_key && typeof obj.own_key === "object"
      ? (obj.own_key as Record<string, unknown>)
      : {};

  return {
    mode: coerceLlmMode(obj.mode),
    local: {
      base_url:
        typeof localObj.base_url === "string" && localObj.base_url.trim()
          ? localObj.base_url.trim()
          : DEFAULT_LOCAL_MODEL_BASE_URL,
      model:
        typeof localObj.model === "string" && localObj.model.trim()
          ? localObj.model.trim()
          : null,
    },
    own_key: {
      key_set: Boolean(ownKeyObj.key_set),
    },
  };
}

export async function getLlmSettings(
  options?: LocalModelClientOptions,
): Promise<LlmSettings> {
  const fetcher = options?.fetcher ?? fetch;
  const apiBase = resolveApiBase(options);

  try {
    const resp = await fetcher(`${apiBase}/settings/llm`, {
      method: "GET",
      credentials: "include",
    });
    if (resp.ok) {
      const parsed = parseLlmSettingsPayload(await resp.json());
      persistLocalModelConfigLocally({
        enabled: parsed.mode === "local",
        base_url: parsed.local.base_url,
        model: parsed.local.model ?? "",
      });
      return parsed;
    }
  } catch {
    // Fall through to local no-AI fallback.
  }

  const saved = loadSavedLocalModelConfig();
  return {
    mode: saved.enabled ? "local" : "none",
    local: {
      base_url: saved.base_url || DEFAULT_LOCAL_MODEL_BASE_URL,
      model: saved.model ? saved.model : null,
    },
    own_key: {
      key_set: false,
    },
  };
}

export async function saveLlmSettings(
  settings: LlmSettingsUpdate,
  options?: LocalModelClientOptions,
): Promise<LlmSettings> {
  const normalizedBaseUrl = normalizeLocalModelBaseUrl(settings.local.base_url);
  const normalizedModel =
    typeof settings.local.model === "string" && settings.local.model.trim()
      ? settings.local.model.trim()
      : null;

  // Never persist any write-only API key in localStorage.
  persistLocalModelConfigLocally({
    enabled: settings.mode === "local",
    base_url: normalizedBaseUrl,
    model: normalizedModel ?? "",
  });

  const wireBody: Record<string, unknown> = {
    mode: settings.mode,
    local: {
      base_url: normalizedBaseUrl,
      model: normalizedModel,
    },
    own_key: {
      key_set: Boolean(settings.own_key.key_set || settings.own_key.api_key),
      ...(settings.own_key.api_key ? { api_key: settings.own_key.api_key } : {}),
    },
  };

  const fetcher = options?.fetcher ?? fetch;
  const apiBase = resolveApiBase(options);

  try {
    const resp = await fetcher(`${apiBase}/settings/llm`, {
      method: "PUT",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(wireBody),
    });
    if (resp.ok) {
      const rawText = await resp.text();
      if (rawText.trim()) {
        return parseLlmSettingsPayload(JSON.parse(rawText));
      }
      return {
        mode: settings.mode,
        local: {
          base_url: normalizedBaseUrl,
          model: normalizedModel,
        },
        own_key: {
          key_set: Boolean(settings.own_key.key_set || settings.own_key.api_key),
        },
      };
    }
    // Surface real server rejections (e.g. 403 impersonation, 422 invalid_base_url, 500)
    // instead of reporting success. Allow 404/503 offline fallback only.
    if (resp.status !== 404 && resp.status !== 503) {
      const err = await readErrorPayload(resp);
      throw new Error(
        err.message || `Could not save LLM settings (HTTP ${resp.status}).`,
      );
    }
  } catch (err) {
    if (err instanceof Error && !(err instanceof TypeError) && !/fetch|network|ECONNREFUSED/i.test(err.message)) {
      throw err;
    }
    // Fall back gracefully when offline or backend route is unavailable.
  }

  return {
    mode: settings.mode,
    local: {
      base_url: normalizedBaseUrl,
      model: normalizedModel,
    },
    own_key: {
      key_set: Boolean(settings.own_key.key_set || settings.own_key.api_key),
    },
  };
}

export async function saveLocalModelConfig(
  config: LocalModelConfig,
  options?: LocalModelClientOptions & { ownKeySet?: boolean },
): Promise<LocalModelConfig> {
  const normalized: LocalModelConfig = {
    enabled: Boolean(config.enabled),
    base_url: normalizeLocalModelBaseUrl(config.base_url),
    model: (config.model || "").trim(),
  };

  const saved = await saveLlmSettings(
    {
      mode: normalized.enabled ? "local" : "none",
      local: {
        base_url: normalized.base_url,
        model: normalized.model || null,
      },
      own_key: {
        key_set: Boolean(options?.ownKeySet),
      },
    },
    options,
  );

  return {
    enabled: saved.mode === "local",
    base_url: saved.local.base_url,
    model: saved.local.model ?? "",
  };
}
