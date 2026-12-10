"use client";

import React, { useState } from "react";
import { Cpu, KeyRound, Play } from "lucide-react";

import { StatusPill } from "@/components/operator/status-pill";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  runOperatorModelCheck,
  type OperatorModelStatus,
} from "@/lib/operator-client";

interface ModelCheckSectionProps {
  status: OperatorModelStatus;
  onUpdated: (next: OperatorModelStatus) => void;
  onMessage: (msg: string) => void;
}

export function ModelCheckSection({
  status,
  onUpdated,
  onMessage,
}: ModelCheckSectionProps) {
  const [provider, setProvider] = useState<"local" | "openai_compatible">(
    status.provider,
  );
  const [baseUrl, setBaseUrl] = useState(
    status.provider === "local"
      ? `http://${status.host || "localhost:11434"}`
      : `https://${status.host || "openrouter.ai"}/api/v1`,
  );
  const [model, setModel] = useState(status.model || "");
  const [apiKey, setApiKey] = useState("");
  const [saveConfig, setSaveConfig] = useState(false);
  const [prompt, setPrompt] = useState("Reply with the single word OK.");
  const [checking, setChecking] = useState(false);

  const pillTone =
    status.status === "needs_action"
      ? "warning"
      : status.status === "ok"
        ? "positive"
        : "neutral";
  const pillLabel =
    status.status === "needs_action"
      ? "Check failed"
      : status.status === "ok"
        ? "Working"
        : "Not checked";

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!model.trim()) {
      onMessage("Enter a model name before running the operator check.");
      return;
    }
    setChecking(true);
    try {
      const res = await runOperatorModelCheck({
        provider,
        base_url: baseUrl.trim() || undefined,
        model: model.trim(),
        api_key: provider === "openai_compatible" && apiKey.trim() ? apiKey.trim() : undefined,
        save_config: saveConfig,
        prompt: prompt.trim() || undefined,
      });
      if (res.ok) {
        const r = res.result;
        onUpdated({
          provider: r.provider,
          model: r.model,
          host: r.host,
          key_set: r.key_set,
          status: r.status,
          last_checked_at: r.checked_at,
          last_check_ok: r.ok,
          last_check_latency_ms: r.latency_ms,
          last_check_reply: r.reply,
          last_check_message: r.message,
          is_sample: false,
        });
        setApiKey("");
        onMessage(r.message);
      } else {
        onMessage(res.detail);
      }
    } finally {
      setChecking(false);
    }
  };

  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between gap-4">
        <CardTitle className="flex items-center gap-2 text-base">
          <Cpu className="h-4 w-4 text-primary" aria-hidden={true} />
          Operator model check
        </CardTitle>
        <StatusPill label={pillLabel} tone={pillTone} />
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        <p className="text-muted-foreground">{status.last_check_message}</p>

        <dl className="grid gap-3 rounded-md border border-border bg-muted/40 p-3 sm:grid-cols-3">
          <div>
            <dt className="text-xs text-muted-foreground">Configured model</dt>
            <dd className="font-medium text-foreground">
              {status.model || "Not set"} ({status.provider === "local" ? "Local" : "External"})
            </dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">Host</dt>
            <dd className="font-medium text-foreground">
              {status.host || "localhost:11434"}
            </dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">Operator key</dt>
            <dd className="font-medium text-foreground">
              {status.key_set ? "Saved (masked)" : "Not saved"}
            </dd>
          </div>
        </dl>

        {status.last_checked_at && (
          <div className="rounded-md border border-border px-3 py-2 text-xs text-muted-foreground">
            <span className="font-medium text-foreground">Last check:</span>{" "}
            {status.last_checked_at}
            {status.last_check_latency_ms !== null
              ? ` · ${status.last_check_latency_ms} ms`
              : ""}
            {status.last_check_reply
              ? ` · Reply: "${status.last_check_reply}"`
              : ""}
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-3">
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="space-y-1.5">
              <Label htmlFor="op-model-provider">Provider</Label>
              <select
                id="op-model-provider"
                value={provider}
                onChange={(e) => {
                  const next = e.target.value as "local" | "openai_compatible";
                  setProvider(next);
                  setBaseUrl(
                    next === "local"
                      ? "http://localhost:11434"
                      : "https://openrouter.ai/api/v1",
                  );
                }}
                className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground"
              >
                <option value="local">Local model (Ollama)</option>
                <option value="openai_compatible">External provider (operator key)</option>
              </select>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="op-model-base-url">Endpoint URL</Label>
              <Input
                id="op-model-base-url"
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                placeholder="http://localhost:11434"
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="op-model-name">Model name</Label>
              <Input
                id="op-model-name"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                placeholder="llama3.2"
              />
            </div>
          </div>

          {provider === "openai_compatible" && (
            <div className="space-y-2 rounded-md border border-border p-3">
              <div className="space-y-1.5">
                <Label htmlFor="op-model-api-key" className="flex items-center gap-1.5">
                  <KeyRound className="h-3.5 w-3.5" aria-hidden={true} />
                  Operator API key (masked, never logged)
                </Label>
                <Input
                  id="op-model-api-key"
                  type="password"
                  autoComplete="off"
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                  placeholder="Enter operator key for this check"
                />
              </div>
              <div className="flex items-center gap-2">
                <Checkbox
                  id="op-model-save-key"
                  checked={saveConfig}
                  onCheckedChange={(val) => setSaveConfig(Boolean(val))}
                />
                <Label htmlFor="op-model-save-key" className="text-xs font-normal text-muted-foreground">
                  Save this operator key for future checks (otherwise discarded after this check). No user key is ever used.
                </Label>
              </div>
            </div>
          )}

          <div className="space-y-1.5">
            <Label htmlFor="op-model-prompt">Test prompt (no user data)</Label>
            <Input
              id="op-model-prompt"
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
            />
          </div>

          <Button type="submit" size="sm" disabled={checking}>
            <Play className="mr-1.5 h-4 w-4" aria-hidden={true} />
            {checking ? "Checking model..." : "Run model check"}
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}
