"use client";

import { NativeSelect } from "@/components/ui/native-select";

import { useEffect, useRef, useState } from "react";

import { Download, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { formatNumber, t, type Locale, type MessageValues } from "@/i18n";
import { API_BASE } from "@/lib/api-base";
import copy from "@/messages/lanes/local-ai.json";

type CopyKey = keyof typeof copy.en;

export function localAiCopy(locale: Locale, key: CopyKey, values: MessageValues = {}): string {
  const template = (copy[locale] as Partial<Record<CopyKey, string>>)[key] ?? copy.en[key];
  return template.replace(/\{(\w+)\}/g, (_match, name: string) => String(values[name] ?? ""));
}

type ModelOption = {
  id: string;
  label: string;
  download_bytes: number | null;
  installed: boolean;
};

type LocalCatalog = {
  models: ModelOption[];
  recommended_model: string;
  server_memory_gb: number | null;
  reachable: boolean;
  error: string | null;
};

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function parseCatalog(value: unknown): LocalCatalog | null {
  if (!record(value) || !Array.isArray(value.models) || typeof value.reachable !== "boolean") {
    return null;
  }
  const models: ModelOption[] = [];
  const ids = new Set<string>();
  for (const model of value.models) {
    if (!record(model) || typeof model.id !== "string" || !model.id.trim()) return null;
    if (ids.has(model.id)) continue;
    ids.add(model.id);
    models.push({
      id: model.id,
      label: typeof model.label === "string" ? model.label : model.id,
      installed: model.installed === true,
      download_bytes:
        typeof model.download_bytes === "number" && Number.isFinite(model.download_bytes)
          ? model.download_bytes
          : null,
    });
  }
  return {
    models,
    recommended_model: typeof value.recommended_model === "string" ? value.recommended_model : "",
    server_memory_gb:
      typeof value.server_memory_gb === "number" && Number.isFinite(value.server_memory_gb)
        ? value.server_memory_gb
        : null,
    reachable: value.reachable,
    error: typeof value.error === "string" ? value.error : null,
  };
}

async function json(response: Response): Promise<unknown> {
  try {
    return await response.json();
  } catch {
    return null;
  }
}

function detail(body: unknown): string | null {
  return record(body) && typeof body.detail === "string" ? body.detail : null;
}

const PRESET_LABELS: Record<string, CopyKey> = {
  "qwen2.5:1.5b-instruct": "memorySmall",
  "qwen3:4b-instruct": "balanced",
  "qwen2.5:7b-instruct": "model7b",
  "qwen2.5:14b-instruct": "model14b",
};

const APPLE_REASONS: Record<string, CopyKey> = {
  binary_missing: "appleBinaryMissing",
  intelligence_disabled: "appleIntelligenceDisabled",
  model_not_ready: "appleModelNotReady",
  device_not_eligible: "appleDeviceNotEligible",
  unsupported_platform: "appleUnsupportedPlatform",
  bridge_unreachable: "appleBridgeUnreachable",
  bridge_unauthorized: "appleBridgeUnauthorized",
  configuration_error: "appleConfigurationError",
  invalid_response: "appleInvalidResponse",
  model_unavailable: "appleModelUnavailable",
  local_deployment_required: "appleLocalDeploymentRequired",
};

type CatalogResult = { key: string; catalog: LocalCatalog | null; error: string | null };
type PullState =
  | { kind: "idle" }
  | { kind: "running" | "done"; baseUrl: string; model: string }
  | { kind: "error"; baseUrl: string; model: string; detail: string | null };

export function OllamaModelFields({
  locale,
  baseUrl,
  model,
  onModelChange,
  disabled = false,
}: {
  locale: Locale;
  baseUrl: string;
  model: string;
  onModelChange: (value: string) => void;
  disabled?: boolean;
}) {
  const [revision, setRevision] = useState(0);
  const [result, setResult] = useState<CatalogResult | null>(null);
  const [custom, setCustom] = useState(false);
  const [pull, setPull] = useState<PullState>({ kind: "idle" });
  const pullController = useRef<AbortController | null>(null);
  const url = baseUrl.trim();
  const queryKey = `${url}\n${revision}`;
  const current = result?.key === queryKey ? result : null;
  const catalog = current?.catalog ?? null;
  const loading = current === null;
  const pulling = pull.kind === "running";
  const options = catalog?.models ?? [];
  const known = options.some((entry) => entry.id === model);
  const selected = options.find((entry) => entry.id === model);

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    // Debounce address edits, and ignore a late response from an earlier address.
    const timer = setTimeout(() => {
      void fetch(`${API_BASE}/llm/local/options?base_url=${encodeURIComponent(url)}`, {
        cache: "no-store",
        signal: controller.signal,
      }).then(async (response) => {
        const body = await json(response);
        if (!active) return;
        setResult({
          key: queryKey,
          catalog: response.ok ? parseCatalog(body) : null,
          error: response.ok ? null : detail(body),
        });
      }).catch((error: unknown) => {
        if (active && !(error instanceof Error && error.name === "AbortError")) {
          setResult({ key: queryKey, catalog: null, error: null });
        }
      });
    }, 250);
    return () => {
      active = false;
      clearTimeout(timer);
      controller.abort();
    };
  }, [url, queryKey]);

  useEffect(() => () => pullController.current?.abort(), []);

  const download = async () => {
    if (pulling || !url || !model.trim() || !catalog?.reachable) return;
    const requestedModel = model.trim();
    const controller = new AbortController();
    pullController.current = controller;
    setPull({ kind: "running", baseUrl: url, model: requestedModel });
    try {
      const response = await fetch(`${API_BASE}/llm/local/pull`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ base_url: url, model: requestedModel, consent: true }),
        signal: controller.signal,
        cache: "no-store",
      });
      const body = await json(response);
      if (controller.signal.aborted) return;
      if (!response.ok || !record(body) || body.ok !== true || body.model !== requestedModel) {
        setPull({ kind: "error", baseUrl: url, model: requestedModel, detail: detail(body) });
        return;
      }
      setPull({ kind: "done", baseUrl: url, model: requestedModel });
      setRevision((value) => value + 1);
    } catch (error) {
      if (!(error instanceof Error && error.name === "AbortError")) {
        setPull({ kind: "error", baseUrl: url, model: requestedModel, detail: null });
      }
    }
  };

  return (
    <div className="grid gap-3 rounded-lg border bg-muted/30 p-4">
      <div className="grid gap-2">
        <Label htmlFor="settings-model">{t(locale, "settings.model")}</Label>
        <NativeSelect
          id="settings-model"
          value={custom || !known ? "__custom" : model}
          disabled={disabled || pulling}
          className="h-11 w-full rounded-lg border border-input bg-background px-3 text-sm sm:h-8"
          onChange={(event) => {
            const value = event.target.value;
            setCustom(value === "__custom");
            onModelChange(value === "__custom" ? "" : value);
          }}
        >
          {options.map((option) => {
            const labelKey = Object.hasOwn(PRESET_LABELS, option.id) ? PRESET_LABELS[option.id] : null;
            const name = labelKey ? localAiCopy(locale, labelKey) : option.label;
            const size = option.download_bytes === null ? "" : ` · ${formatNumber(locale, option.download_bytes / 1e9, { maximumFractionDigits: 1 })} GB`;
            const installed = option.installed ? ` · ${localAiCopy(locale, "installed")}` : "";
            return <option key={option.id} value={option.id}>{`${name} · ${option.id}${size}${installed}`}</option>;
          })}
          <option value="__custom">{localAiCopy(locale, "customModel")}</option>
        </NativeSelect>
        {custom || !known ? (
          <>
            <Label htmlFor="settings-custom-model">{localAiCopy(locale, "modelId")}</Label>
            <Input
              id="settings-custom-model"
              value={model}
              onChange={(event) => onModelChange(event.target.value)}
              disabled={disabled || pulling}
              autoComplete="off"
              placeholder="my-model:latest"
              className="h-11 sm:h-8"
            />
          </>
        ) : null}
      </div>
      <p className="text-xs text-muted-foreground">{localAiCopy(locale, "sizeHint")}</p>
      {loading ? <p role="status" className="text-sm">{localAiCopy(locale, "checkingOllama")}</p> : null}
      {!loading && !catalog ? (
        <p role="alert" className="text-sm text-destructive">{current?.error ?? localAiCopy(locale, "catalogFailed")}</p>
      ) : null}
      {catalog?.server_memory_gb !== null && catalog?.server_memory_gb !== undefined ? (
        <p className="text-xs text-muted-foreground">
          {localAiCopy(locale, "serverMemory", { memory: formatNumber(locale, catalog.server_memory_gb, { maximumFractionDigits: 1 }) })}
        </p>
      ) : null}
      {catalog?.recommended_model ? (
        <p className="text-xs text-muted-foreground">{localAiCopy(locale, "recommendation", { model: catalog.recommended_model })}</p>
      ) : null}
      {catalog && !catalog.reachable ? (
        <p role="alert" className="text-sm text-destructive">{catalog.error ?? localAiCopy(locale, "ollamaUnavailable")}</p>
      ) : null}
      <p className="text-xs text-muted-foreground">{localAiCopy(locale, "downloadHint", { url: url || "—" })}</p>
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" className="min-h-11 sm:min-h-8" disabled={disabled || loading || pulling} onClick={() => setRevision((value) => value + 1)}>
          <RefreshCw aria-hidden />
          {localAiCopy(locale, "refreshModels")}
        </Button>
        <Button type="button" variant="outline" className="min-h-11 sm:min-h-8" disabled={disabled || pulling || !catalog?.reachable || !model.trim() || selected?.installed} aria-busy={pulling} onClick={() => void download()}>
          <Download aria-hidden />
          {pulling ? localAiCopy(locale, "downloading") : selected?.installed ? localAiCopy(locale, "alreadyInstalled") : localAiCopy(locale, "downloadSelected")}
        </Button>
      </div>
      {pull.kind === "running" ? <p role="status" className="text-sm">{localAiCopy(locale, "downloadRunning", { model: pull.model, url: pull.baseUrl })}</p> : null}
      {pull.kind === "done" ? <p role="status" className="text-sm">{localAiCopy(locale, "downloadDone", { model: pull.model, url: pull.baseUrl })}</p> : null}
      {pull.kind === "error" ? <p role="alert" className="text-sm text-destructive">{pull.detail ?? localAiCopy(locale, "downloadFailed")}</p> : null}
    </div>
  );
}

export function AppleModelStatus({ locale }: { locale: Locale }) {
  const [revision, setRevision] = useState(0);
  const [result, setResult] = useState<{ revision: number; available: boolean; reason: string | null } | null>(null);
  const current = result?.revision === revision ? result : null;
  const reasonKey = current?.reason && Object.hasOwn(APPLE_REASONS, current.reason)
    ? APPLE_REASONS[current.reason]
    : "appleUnknown";

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    void fetch(`${API_BASE}/llm/models`, { cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        const body = await json(response);
        if (!active) return;
        const providers = response.ok && record(body) && Array.isArray(body.providers) ? body.providers : [];
        const apple = providers.find((entry: unknown) => record(entry) && entry.id === "apple_local");
        setResult({
          revision,
          available: record(apple) && apple.available === true,
          reason: record(apple) && typeof apple.unavailable_reason === "string" ? apple.unavailable_reason : null,
        });
      }).catch((error: unknown) => {
        if (active && !(error instanceof Error && error.name === "AbortError")) {
          setResult({ revision, available: false, reason: null });
        }
      });
    return () => { active = false; controller.abort(); };
  }, [revision]);

  return (
    <div className="grid gap-2 rounded-lg border bg-muted/30 p-4">
      <p className="text-sm font-medium">Apple Foundation Models</p>
      <p className="font-mono text-xs">apple-foundation-model</p>
      <p className="text-sm" role="status">
        {current === null ? localAiCopy(locale, "checkingApple") : current.available ? localAiCopy(locale, "appleReady") : localAiCopy(locale, "appleUnavailable")}
      </p>
      {current && !current.available ? <p className="text-sm text-muted-foreground">{localAiCopy(locale, reasonKey)}</p> : null}
      <p className="text-xs text-muted-foreground">{localAiCopy(locale, "appleSetup")}</p>
      <a className="text-sm underline underline-offset-2" href="https://github.com/sipyourdrink-ltd/hireex/blob/main/native/apple-foundation/README.md" target="_blank" rel="noreferrer">
        {localAiCopy(locale, "appleSetupGuide")}
      </a>
      <Button type="button" variant="outline" className="min-h-11 w-fit sm:min-h-8" disabled={current === null} onClick={() => setRevision((value) => value + 1)}>
          <RefreshCw aria-hidden />
        {localAiCopy(locale, "checkApple")}
      </Button>
    </div>
  );
}
