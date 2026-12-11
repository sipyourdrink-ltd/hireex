"use client";

import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import type { Locale } from "@/i18n";
import { API_BASE } from "@/lib/api-base";
import copy from "@/messages/lanes/pack-subscription.json";

const PATH = "/api/settings/pack-subscription";

type Config = {
  index_url: string;
  regions: string[];
  role_families: string[];
  interval_hours: number | null;
};

type Subscription = {
  config: Config;
  last_success_at: string | null;
  pinned_publisher_key: string | null;
  last_error: string | null;
  paused: boolean;
};

const EMPTY = { url: "", regions: "", roles: "", hours: "" };

function formFor(config: Config | undefined) {
  if (!config) return EMPTY;
  return {
    url: config.index_url,
    regions: config.regions.join(", "),
    roles: config.role_families.join(", "),
    hours: config.interval_hours?.toString() ?? "",
  };
}

function labels(value: string): string[] {
  return [...new Set(value.split(",").map((label) => label.trim()).filter(Boolean))];
}

export function PackSubscriptionPanel({ locale, onImportsChanged }: {
  locale: Locale;
  onImportsChanged?: () => void;
}) {
  const strings = copy[locale];
  const [ready, setReady] = useState(false);
  const [current, setCurrent] = useState<Subscription | null>(null);
  const [form, setForm] = useState(EMPTY);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [confirm, setConfirm] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      try {
        const response = await fetch(`${API_BASE}${PATH}`, {
          cache: "no-store", signal: controller.signal,
        });
        if (!response.ok) return;
        const subscription: Subscription | null = await response.json();
        if (controller.signal.aborted) return;
        setCurrent(subscription);
        setForm(formFor(subscription?.config));
        setReady(true);
      } catch {
        // The rest of Settings is available when this feature is unavailable.
      }
    }
    void load();
    return () => controller.abort();
  }, []);

  async function update(method: "PUT" | "POST" | "DELETE", body?: Config | { keep_imported: boolean }) {
    setBusy(true);
    setFailed(false);
    try {
      const suffix = method === "POST" ? "/refresh" : "";
      const response = await fetch(`${API_BASE}${PATH}${suffix}`, {
        method,
        headers: body ? { "Content-Type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined,
        cache: "no-store",
      });
      if (!response.ok) throw new Error("Pack subscription request failed");
      const subscription: Subscription | null = method === "DELETE" ? null : await response.json();
      setCurrent(subscription);
      setForm(formFor(subscription?.config));
      setConfirm(false);
      if (method === "POST" || method === "DELETE") onImportsChanged?.();
    } catch {
      setFailed(true);
      setConfirm(false);
    } finally {
      setBusy(false);
    }
  }

  if (!ready) return null;
  return (
    <Card className="mt-4">
      <CardHeader>
        <CardTitle>{strings.title}</CardTitle>
        <CardDescription>{strings.description}</CardDescription>
      </CardHeader>
      <CardContent className="grid gap-4">
        <form className="grid gap-4" onSubmit={(event) => {
          event.preventDefault();
          void update("PUT", {
            index_url: form.url.trim(),
            regions: labels(form.regions),
            role_families: labels(form.roles),
            interval_hours: form.hours ? Number(form.hours) : null,
          });
        }}>
          <fieldset disabled={busy} className="grid gap-3">
            <div className="grid gap-1">
              <Label htmlFor="pack-index-url">{strings.url}</Label>
              <Input id="pack-index-url" dir="ltr" type="url" value={form.url} required
                onChange={(event) => setForm({ ...form, url: event.target.value })} />
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="grid gap-1">
                <Label htmlFor="pack-regions">{strings.regions}</Label>
                <Input id="pack-regions" value={form.regions} required
                  onChange={(event) => setForm({ ...form, regions: event.target.value })} />
              </div>
              <div className="grid gap-1">
                <Label htmlFor="pack-roles">{strings.roles}</Label>
                <Input id="pack-roles" value={form.roles} required
                  onChange={(event) => setForm({ ...form, roles: event.target.value })} />
              </div>
            </div>
            <div className="grid gap-1">
              <Label htmlFor="pack-hours">{strings.interval}</Label>
              <Input id="pack-hours" type="number" min={1} max={8760} step={1} value={form.hours}
                onChange={(event) => setForm({ ...form, hours: event.target.value })} />
            </div>
            <div className="flex flex-wrap gap-2">
              <Button type="submit">{strings.save}</Button>
              {current && (
                <>
                  <Button type="button" variant="outline" disabled={current.paused}
                    onClick={() => void update("POST")}>{strings.refresh}</Button>
                  <Button type="button" variant="outline" onClick={() => setConfirm(true)}>
                    {strings.remove}
                  </Button>
                </>
              )}
            </div>
          </fieldset>
        </form>
        <div role="status" aria-live="polite" className="grid gap-1 text-sm text-muted-foreground">
          {current ? (
            <>
              {current.last_success_at ? (
                <p>{strings.last} <time dateTime={current.last_success_at}>
                  {new Date(current.last_success_at).toLocaleString(locale)}
                </time></p>
              ) : <p>{strings.never}</p>}
              {current.pinned_publisher_key && (
                <p>{strings.key} <code dir="ltr" className="break-all">{current.pinned_publisher_key}</code></p>
              )}
              {current.paused && <p>{strings.paused}</p>}
              {current.last_error && <p>{current.last_error}</p>}
            </>
          ) : <p>{strings.off}</p>}
        </div>
        {failed && <p role="alert" className="text-sm text-destructive">{strings.failed}</p>}
        <Dialog open={confirm} onOpenChange={setConfirm}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{strings.confirm}</DialogTitle>
              <DialogDescription>{strings.removeDescription}</DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setConfirm(false)}>{strings.cancel}</Button>
              <Button type="button" disabled={busy} onClick={() => void update("DELETE", { keep_imported: true })}>
                {strings.keep}
              </Button>
              <Button type="button" variant="outline" disabled={busy}
                onClick={() => void update("DELETE", { keep_imported: false })}>{strings.discard}</Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </CardContent>
    </Card>
  );
}
