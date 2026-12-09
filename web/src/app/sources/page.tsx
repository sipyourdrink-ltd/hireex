"use client";

import React, { useEffect, useState } from "react";
import { KeyRound, Lock, Plus, Save, Search, X } from "lucide-react";

import { AppShell } from "@/components/app-shell";
import { LocalModelPanel } from "@/components/local-model-panel";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  fetchDiscoveryStatus,
  fetchSettings,
  fetchSources,
  fetchUserPreferences,
  saveSettings,
  saveUserPreferences,
  updateDiscoverySchedule,
} from "@/lib/api-client";
import { SAMPLE_SOURCES } from "@/lib/sample-data";
import type { SettingsPayload, SourceDescriptor } from "@/lib/types";
import { useWorkspace } from "@/lib/workspace-context";

export default function SourcesPage() {
  const {
    enabledSources,
    setEnabledSources,
    followedCompanies,
    setFollowedCompanies,
    keywords,
    setKeywords,
    localModel,
    setLocalModel,
    aiKeyConfigured,
    setAiKeyConfigured,
    tavilyOptedIn,
    setTavilyOptedIn,
    tavilyKeyConfigured,
    setTavilyKeyConfigured,
  } = useWorkspace();

  const [sources, setSources] = useState<SourceDescriptor[]>(SAMPLE_SOURCES);
  const [isSample, setIsSample] = useState(true);
  const [settings, setSettings] = useState<SettingsPayload | null>(null);
  const [companyDraft, setCompanyDraft] = useState("");
  const [keywordDraft, setKeywordDraft] = useState("");
  const [cadenceMinutes, setCadenceMinutes] = useState(360);
  const [scheduleEnabled, setScheduleEnabled] = useState(false);
  const [openRouterKey, setOpenRouterKey] = useState("");
  const [modelDefault, setModelDefault] = useState("");
  const [tavilyKey, setTavilyKey] = useState("");
  const [saveMessage, setSaveMessage] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    Promise.all([
      fetchSources(),
      fetchSettings(),
      fetchDiscoveryStatus(),
      fetchUserPreferences(),
    ]).then(([srcRes, setRes, discRes, prefRes]) => {
      if (!active) return;
      setSources(srcRes.sources);
      setIsSample(srcRes.is_sample || setRes.is_sample);
      setSettings(setRes.settings);
      setModelDefault(setRes.settings.model_default || "");
      setCadenceMinutes(discRes.schedule.cadence_minutes);
      setScheduleEnabled(discRes.schedule.enabled);
      if (setRes.settings.openrouter_api_key) {
        setAiKeyConfigured(true);
      }
      if (setRes.settings.tavily_api_key) {
        setTavilyKeyConfigured(true);
      }
      if (prefRes.ok && prefRes.data) {
        if (prefRes.data.followed_companies.length > 0) {
          setFollowedCompanies(prefRes.data.followed_companies);
        }
        if (prefRes.data.keywords.length > 0) {
          setKeywords(prefRes.data.keywords);
        }
        if (Object.keys(prefRes.data.enabled_sources).length > 0) {
          setEnabledSources(prefRes.data.enabled_sources);
        }
      }
    });
    return () => {
      active = false;
    };
  }, [
    setAiKeyConfigured,
    setEnabledSources,
    setFollowedCompanies,
    setKeywords,
    setTavilyKeyConfigured,
  ]);

  const handleSaveAll = async () => {
    setSaveMessage(null);
    const hasOrKey = Boolean(openRouterKey.trim()) || aiKeyConfigured;
    if (openRouterKey.trim()) {
      setAiKeyConfigured(true);
    }
    const hasTavilyKey =
      tavilyOptedIn && (Boolean(tavilyKey.trim()) || tavilyKeyConfigured);
    if (tavilyOptedIn && tavilyKey.trim()) {
      setTavilyKeyConfigured(true);
    } else if (!tavilyOptedIn) {
      setTavilyKeyConfigured(false);
      setTavilyKey("");
    }

    await Promise.all([
      updateDiscoverySchedule({
        enabled: scheduleEnabled,
        cadence_minutes: cadenceMinutes,
      }),
      saveUserPreferences({
        followed_companies: followedCompanies,
        keywords,
        enabled_sources: enabledSources,
      }),
    ]);

    const payload: SettingsPayload = {
      // Preserve local-model backend mode when local model is enabled (H7-1 / F7-2).
      backend: localModel.enabled
        ? "ollama"
        : (settings?.backend && settings.backend !== "ollama"
            ? settings.backend
            : "openrouter"),
      model_default: modelDefault.trim(),
      model_fallback: settings?.model_fallback ?? "",
      base_url: settings?.base_url ?? "https://openrouter.ai/api/v1",
      prefilter_model: settings?.prefilter_model ?? null,
      openrouter_api_key: openRouterKey.trim() || null,
      // Explicitly send empty string on opt-out so backend clears the stored key (F7-7).
      tavily_api_key: tavilyOptedIn ? tavilyKey.trim() || null : "",
      source_enabled: enabledSources,
      auto_pipeline: scheduleEnabled,
    };

    const res = await saveSettings(payload);
    setSaveMessage(
      res.ok
        ? "Sources, followed companies, keywords, schedule, and provider settings saved."
        : `Saved locally in this browser. ${hasOrKey || hasTavilyKey ? "Connect the backend API to sync provider keys." : "Connect the backend API to sync settings."}`,
    );
  };

  const addCompany = () => {
    const clean = companyDraft.trim();
    if (!clean) return;
    setFollowedCompanies([...new Set([...followedCompanies, clean])]);
    setCompanyDraft("");
  };

  const addKeyword = () => {
    const clean = keywordDraft.trim();
    if (!clean) return;
    setKeywords([...new Set([...keywords, clean])]);
    setKeywordDraft("");
  };

  return (
    <AppShell
      title="Sources & AI"
      description="Choose public job boards, companies, keywords, check frequency, and optional AI."
      isSample={isSample}
      primaryAction={
        <Button type="button" size="sm" onClick={handleSaveAll}>
          <Save className="mr-1.5 h-4 w-4" aria-hidden={true} />
          Save changes
        </Button>
      }
    >
      {saveMessage && (
        <p role="status" aria-live="polite" className="text-sm font-medium text-foreground">
          {saveMessage}
        </p>
      )}

      <div className="grid gap-6 lg:grid-cols-2">
        {/* Public job boards */}
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Public job boards</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <p className="text-sm text-muted-foreground">
              Turn supported public boards on or off. Only enabled sources are
              checked during discovery.
            </p>
            {sources.map((src) => {
              const checked =
                enabledSources[src.name] !== undefined
                  ? enabledSources[src.name]
                  : src.enabled;
              return (
                <div
                  key={src.name}
                  className="flex items-center justify-between rounded-md border border-border px-3 py-2.5"
                >
                  <div>
                    <Label
                      htmlFor={`source-toggle-${src.name}`}
                      className="text-sm font-medium"
                    >
                      {src.label}
                    </Label>
                    <p className="text-xs text-muted-foreground">
                      Public listings only
                    </p>
                  </div>
                  <Switch
                    id={`source-toggle-${src.name}`}
                    checked={checked}
                    onCheckedChange={(val) =>
                      setEnabledSources({
                        ...enabledSources,
                        [src.name]: Boolean(val),
                      })
                    }
                  />
                </div>
              );
            })}
          </CardContent>
        </Card>

        {/* Companies, keywords, and schedule cadence */}
        <Card>
          <CardHeader>
            <CardTitle className="text-base">
              Companies, keywords, and schedule
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-5">
            <div className="space-y-2">
              <Label htmlFor="add-company-input">Companies to follow</Label>
              <div className="flex gap-2">
                <Input
                  id="add-company-input"
                  value={companyDraft}
                  onChange={(e) => setCompanyDraft(e.target.value)}
                  placeholder="Add company name"
                />
                <Button type="button" variant="outline" onClick={addCompany}>
                  <Plus className="mr-1 h-4 w-4" aria-hidden={true} />
                  Add
                </Button>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {followedCompanies.map((name) => (
                  <span
                    key={name}
                    className="inline-flex items-center gap-1 rounded-md border border-border bg-muted px-2 py-1 text-xs"
                  >
                    <span>{name}</span>
                    <button
                      type="button"
                      aria-label={`Remove ${name}`}
                      onClick={() =>
                        setFollowedCompanies(
                          followedCompanies.filter((c) => c !== name),
                        )
                      }
                      className="text-muted-foreground hover:text-foreground"
                    >
                      <X className="h-3 w-3" aria-hidden={true} />
                    </button>
                  </span>
                ))}
              </div>
            </div>

            <div className="space-y-2">
              <Label htmlFor="add-keyword-input">Keywords</Label>
              <div className="flex gap-2">
                <Input
                  id="add-keyword-input"
                  value={keywordDraft}
                  onChange={(e) => setKeywordDraft(e.target.value)}
                  placeholder="Add skill or role keyword"
                />
                <Button type="button" variant="outline" onClick={addKeyword}>
                  <Plus className="mr-1 h-4 w-4" aria-hidden={true} />
                  Add
                </Button>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {keywords.map((kw) => (
                  <span
                    key={kw}
                    className="inline-flex items-center gap-1 rounded-md border border-border bg-muted px-2 py-1 text-xs"
                  >
                    <span>{kw}</span>
                    <button
                      type="button"
                      aria-label={`Remove keyword ${kw}`}
                      onClick={() =>
                        setKeywords(keywords.filter((k) => k !== kw))
                      }
                      className="text-muted-foreground hover:text-foreground"
                    >
                      <X className="h-3 w-3" aria-hidden={true} />
                    </button>
                  </span>
                ))}
              </div>
            </div>

            <div className="space-y-3 border-t border-border pt-4">
              <div className="flex items-center justify-between">
                <Label htmlFor="schedule-enabled-toggle" className="text-sm">
                  Check automatically on a schedule
                </Label>
                <Switch
                  id="schedule-enabled-toggle"
                  checked={scheduleEnabled}
                  onCheckedChange={(v) => setScheduleEnabled(Boolean(v))}
                />
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="cadence-select">How often to look</Label>
                <select
                  id="cadence-select"
                  value={String(cadenceMinutes)}
                  onChange={(e) => setCadenceMinutes(Number(e.target.value))}
                  className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground"
                >
                  <option value="60">Every hour</option>
                  <option value="360">Every 6 hours</option>
                  <option value="720">Every 12 hours</option>
                  <option value="1440">Once a day</option>
                  <option value="10080">Once a week</option>
                </select>
              </div>
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Local model (UI Rules §4) */}
      <LocalModelPanel value={localModel} onChange={setLocalModel} />

      {/* Own AI API key (UI Rules §5) */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <KeyRound className="h-4 w-4 text-primary" aria-hidden={true} />
            Own AI provider key (optional)
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <p className="flex items-center gap-2 rounded-md bg-muted px-3 py-2 text-sm text-muted-foreground">
            <Lock className="h-4 w-4 shrink-0 text-primary" aria-hidden={true} />
            <span>
              {aiKeyConfigured
                ? "Using your own API key. Hireex never supplies a shared or default key."
                : "Off: no API key entered. Hireex never sends your data to an AI provider unless you enter your own key or enable a local model."}
            </span>
          </p>

          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="openrouter-api-key">OpenRouter API key</Label>
              <Input
                id="openrouter-api-key"
                type="password"
                value={openRouterKey}
                onChange={(e) => setOpenRouterKey(e.target.value)}
                placeholder="Enter your own key"
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="openrouter-model-name">Preferred model</Label>
              <Input
                id="openrouter-model-name"
                value={modelDefault}
                onChange={(e) => setModelDefault(e.target.value)}
                placeholder="Choose a model name when using your key"
              />
            </div>
          </div>
        </CardContent>
      </Card>

      {/* Tavily web search with mandatory disclosure & explicit opt-in (UI Rules §5) */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <Search className="h-4 w-4 text-primary" aria-hidden={true} />
            Web search via Tavily (optional)
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="rounded-md border border-border bg-muted p-3 text-sm text-foreground">
            <p>
              <strong>Disclosure:</strong> If you enable Tavily web search, your
              search queries go to Tavily and may be used to train its models.
              Nothing from your CV, profile, or private notes is sent to Tavily.
              Web search runs only on your own Tavily API key.
            </p>
          </div>

          <div className="flex items-start gap-2.5">
            <Checkbox
              id="tavily-opt-in"
              checked={tavilyOptedIn}
              onCheckedChange={(checked) => setTavilyOptedIn(Boolean(checked))}
              className="mt-0.5"
            />
            <Label htmlFor="tavily-opt-in" className="text-sm leading-snug">
              I understand that search queries are sent to Tavily and want to
              turn on Tavily web search with my own key.
            </Label>
          </div>

          {tavilyOptedIn ? (
            <div className="space-y-1.5">
              <Label htmlFor="tavily-api-key">Your Tavily API key</Label>
              <Input
                id="tavily-api-key"
                type="password"
                value={tavilyKey}
                onChange={(e) => setTavilyKey(e.target.value)}
                placeholder="Enter your own Tavily key"
              />
              {!tavilyKey.trim() && !tavilyKeyConfigured && (
                <p className="text-xs text-muted-foreground">
                  Web search stays off until you enter your own Tavily API key.
                </p>
              )}
            </div>
          ) : (
            <p className="text-sm text-muted-foreground">
              Tavily web search is off. Public job boards above work without it.
            </p>
          )}
        </CardContent>
      </Card>
    </AppShell>
  );
}
