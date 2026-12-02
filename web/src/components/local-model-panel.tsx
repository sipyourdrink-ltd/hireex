"use client";

import React, { useState } from "react";
import { CheckCircle2, Cpu, PlugZap, RefreshCw } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  DEFAULT_LOCAL_MODEL_BASE_URL,
  saveLocalModelConfig,
  testLocalModelConnection,
} from "@/lib/local-model-client";
import type { LocalModelConfig, LocalModelItem } from "@/lib/types";

interface LocalModelPanelProps {
  value: LocalModelConfig;
  onChange: (next: LocalModelConfig) => void;
}

export function LocalModelPanel({ value, onChange }: LocalModelPanelProps) {
  const [testing, setTesting] = useState(false);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [statusOk, setStatusOk] = useState<boolean | null>(null);
  const [models, setModels] = useState<LocalModelItem[]>([]);

  const handleTest = async () => {
    setTesting(true);
    setStatusMessage(null);
    const result = await testLocalModelConnection(value.base_url, value.model);
    setTesting(false);
    setStatusOk(result.ok);
    setStatusMessage(result.message);
    if (result.models.length > 0) {
      setModels(result.models);
      if (!value.model) {
        onChange({ ...value, model: result.models[0].name });
      }
    }
  };

  const handleSave = async () => {
    try {
      const saved = await saveLocalModelConfig(value);
      onChange(saved);
      setStatusOk(true);
      setStatusMessage("Local model settings saved.");
    } catch (err) {
      setStatusOk(false);
      setStatusMessage(
        err instanceof Error ? err.message : "Could not save local model settings.",
      );
    }
  };

  return (
    <div className="space-y-4 rounded-lg border border-border bg-card p-4">
      <div className="flex items-start justify-between gap-4">
        <div className="space-y-1">
          <div className="flex items-center gap-2 text-sm font-medium text-foreground">
            <Cpu className="h-4 w-4 text-primary" aria-hidden={true} />
            <span>Local model</span>
          </div>
          <p className="text-sm text-muted-foreground">
            Runs on your computer. Your CV, notes, and postings never leave your
            machine.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Label htmlFor="local-model-enabled" className="text-sm">
            Enable
          </Label>
          <Switch
            id="local-model-enabled"
            checked={value.enabled}
            onCheckedChange={(checked) =>
              onChange({ ...value, enabled: Boolean(checked) })
            }
          />
        </div>
      </div>

      <div className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-1.5">
          <Label htmlFor="local-model-base-url">Base URL</Label>
          <Input
            id="local-model-base-url"
            type="url"
            value={value.base_url}
            placeholder={DEFAULT_LOCAL_MODEL_BASE_URL}
            onChange={(e) => onChange({ ...value, base_url: e.target.value })}
          />
          <p className="text-xs text-muted-foreground">
            Default: {DEFAULT_LOCAL_MODEL_BASE_URL} (Ollama or compatible local
            server).
          </p>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="local-model-picker">Model</Label>
          {models.length > 0 ? (
            <select
              id="local-model-picker"
              value={value.model}
              onChange={(e) => onChange({ ...value, model: e.target.value })}
              className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground"
            >
              <option value="">Choose a model</option>
              {models.map((item) => (
                <option key={item.name} value={item.name}>
                  {item.size_label
                    ? `${item.name} (${item.size_label})`
                    : item.name}
                </option>
              ))}
            </select>
          ) : (
            <Input
              id="local-model-picker"
              value={value.model}
              placeholder="e.g. llama3.2 or qwen2.5:7b"
              onChange={(e) => onChange({ ...value, model: e.target.value })}
            />
          )}
          <p className="text-xs text-muted-foreground">
            Test connection to load installed models automatically, or enter a
            model name.
          </p>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={handleTest}
          disabled={testing}
        >
          {testing ? (
            <RefreshCw className="mr-1.5 h-4 w-4 motion-safe:animate-spin" aria-hidden={true} />
          ) : (
            <PlugZap className="mr-1.5 h-4 w-4" aria-hidden={true} />
          )}
          Test connection
        </Button>
        <Button type="button" size="sm" onClick={handleSave}>
          Save local model
        </Button>
      </div>

      {statusMessage && (
        <p
          role="status"
          aria-live="polite"
          className={`flex items-center gap-2 text-sm ${
            statusOk ? "text-foreground" : "text-muted-foreground"
          }`}
        >
          {statusOk && (
            <CheckCircle2 className="h-4 w-4 text-primary" aria-hidden={true} />
          )}
          <span>{statusMessage}</span>
        </p>
      )}
    </div>
  );
}
