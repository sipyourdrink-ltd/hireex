"use client";

import { useEffect, useRef, useState } from "react";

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

const PATH = "/settings/pack-subscription";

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
  pending_publisher_key: string | null;
  pending_preview_id: string | null;
  last_error: string | null;
  paused: boolean;
};

type PublisherConfirmation = { confirm_publisher_key: string; preview_id: string };

type Update =
  | { kind: "save"; body: Config }
  | { kind: "preview" | "refresh" | "cancel" }
  | { kind: "confirm"; body: PublisherConfirmation }
  | { kind: "remove"; body: { keep_imported: boolean } };

const EMPTY = { url: "", regions: "", roles: "", hours: "" };

function pendingConfirmation(subscription: Subscription | null): PublisherConfirmation | null {
  if (!subscription || subscription.paused || subscription.pinned_publisher_key) return null;
  const { pending_publisher_key, pending_preview_id } = subscription;
  return pending_publisher_key && pending_preview_id
    ? { confirm_publisher_key: pending_publisher_key, preview_id: pending_preview_id }
    : null;
}

async function readSubscription(signal?: AbortSignal): Promise<Subscription | null> {
  const response = await fetch(`${API_BASE}${PATH}`, { cache: "no-store", signal });
  if (!response.ok) throw new Error("Pack subscription request failed");
  return response.json();
}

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
  const [failed, setFailed] = useState<"failed" | "stalePreview" | null>(null);
  const [dialog, setDialog] = useState<"review" | "remove" | null>(null);
  const refreshButton = useRef<HTMLButtonElement>(null);
  const pending = pendingConfirmation(current);

  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      try {
        const subscription = await readSubscription(controller.signal);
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

  async function update(action: Update) {
    const { kind } = action;
    const method = kind === "save" ? "PUT" : kind === "remove" || kind === "cancel" ? "DELETE" : "POST";
    const suffix = kind === "cancel" ? "/preview" : method === "POST" ? "/refresh" : "";
    const body = "body" in action ? action.body : undefined;
    setBusy(true);
    setFailed(null);
    try {
      const response = await fetch(`${API_BASE}${PATH}${suffix}`, {
        method,
        headers: body ? { "Content-Type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined,
        cache: "no-store",
      });
      if (kind === "confirm" && response.status === 409) {
        const latest = await readSubscription().catch(() => undefined);
        if (latest !== undefined) {
          setCurrent(latest);
          setForm(formFor(latest?.config));
        } else if (current) {
          setCurrent({ ...current, pending_publisher_key: null, pending_preview_id: null });
        }
        setDialog(null);
        setFailed("stalePreview");
        return;
      }
      if (!response.ok) throw new Error("Pack subscription request failed");
      const subscription: Subscription | null = kind === "remove" ? null : await response.json();
      setCurrent(subscription);
      if (kind === "save" || kind === "remove" || kind === "refresh") {
        setForm(formFor(subscription?.config));
      }
      const reviewing = (kind === "preview" || kind === "confirm") && pendingConfirmation(subscription);
      setDialog(reviewing ? "review" : null);
      if (kind === "confirm" && reviewing) setFailed("failed");

      const confirmed = kind === "confirm" && subscription?.last_success_at &&
        subscription.pinned_publisher_key === action.body.confirm_publisher_key;
      const refreshed = kind === "refresh" && subscription?.last_success_at &&
        subscription.last_success_at !== current?.last_success_at;
      if (confirmed || refreshed || kind === "remove") onImportsChanged?.();
    } catch {
      setFailed("failed");
      if (kind === "remove") setDialog(null);
    } finally {
      setBusy(false);
    }
  }

  function refreshOrReview() {
    if (pending) {
      setFailed(null);
      setDialog("review");
    } else {
      void update({ kind: current?.pinned_publisher_key ? "refresh" : "preview" });
    }
  }

  if (!ready) return null;
  const error = failed && <p role="alert" className="text-sm text-destructive">{strings[failed]}</p>;
  return (
    <Card className="mt-4">
      <CardHeader>
        <CardTitle>{strings.title}</CardTitle>
        <CardDescription>{strings.description}</CardDescription>
      </CardHeader>
      <CardContent className="grid gap-4">
        <form className="grid gap-4" onSubmit={(event) => {
          event.preventDefault();
          void update({ kind: "save", body: {
            index_url: form.url.trim(),
            regions: labels(form.regions),
            role_families: labels(form.roles),
            interval_hours: form.hours ? Number(form.hours) : null,
          } });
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
                  <Button ref={refreshButton} type="button" variant="outline" disabled={current.paused}
                    onClick={refreshOrReview}>
                    {current.pinned_publisher_key ? strings.refresh : pending ? strings.reviewKey : strings.previewKey}
                  </Button>
                  <Button type="button" variant="outline" onClick={() => setDialog("remove")}>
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
              {!current.paused && !current.pinned_publisher_key && current.config.interval_hours != null && (
                <p>{strings.scheduledPaused}</p>
              )}
              {current.last_error && <p>{current.last_error}</p>}
            </>
          ) : <p>{strings.off}</p>}
        </div>
        {dialog !== "review" && error}
        <Dialog open={dialog === "review" && pending !== null} onOpenChange={(open) => {
          if (!open && !busy) setDialog(null);
        }}>
          <DialogContent showCloseButton={!busy} onCloseAutoFocus={(event) => {
            if (refreshButton.current && !refreshButton.current.disabled) {
              event.preventDefault();
              refreshButton.current.focus();
            }
          }}>
            <DialogHeader>
              <DialogTitle>{strings.reviewKey}</DialogTitle>
              <DialogDescription>{strings.verifyKey}</DialogDescription>
            </DialogHeader>
            <div className="grid gap-2">
              <div>
                <p>{strings.url}</p>
                <p dir="ltr" className="break-all">{current?.config.index_url}</p>
              </div>
              <div>
                <p>{strings.publisherKey}</p>
                <code dir="ltr" className="block break-all">{pending?.confirm_publisher_key}</code>
              </div>
            </div>
            {error}
            <DialogFooter>
              <Button type="button" variant="outline" disabled={busy} onClick={() => void update({ kind: "cancel" })}>
                {strings.cancel}
              </Button>
              <Button type="button" disabled={busy || !pending} onClick={() => {
                if (pending) void update({ kind: "confirm", body: pending });
              }}>
                {strings.confirmImport}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
        <Dialog open={dialog === "remove"} onOpenChange={(open) => {
          if (!open && !busy) setDialog(null);
        }}>
          <DialogContent showCloseButton={!busy}>
            <DialogHeader>
              <DialogTitle>{strings.confirm}</DialogTitle>
              <DialogDescription>{strings.removeDescription}</DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <Button type="button" variant="outline" disabled={busy} onClick={() => setDialog(null)}>
                {strings.cancel}
              </Button>
              <Button type="button" disabled={busy} onClick={() => void update({ kind: "remove", body: { keep_imported: true } })}>
                {strings.keep}
              </Button>
              <Button type="button" variant="outline" disabled={busy}
                onClick={() => void update({ kind: "remove", body: { keep_imported: false } })}>{strings.discard}</Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </CardContent>
    </Card>
  );
}
