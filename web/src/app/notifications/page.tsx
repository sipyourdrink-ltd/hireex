"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  ArrowRight,
  Check,
  CheckCheck,
  ChevronLeft,
  ChevronRight,
  Save,
} from "lucide-react";

import { AppShell } from "@/components/app-shell";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  fetchAlertPreferences,
  fetchAlerts,
  markAlertDone,
  markAllAlertsDone,
  saveAlertPreferences,
} from "@/lib/api-client";
import { SAMPLE_ALERT_PREFS } from "@/lib/sample-data";
import type { AlertEntry, AlertPreferences, EmailFrequency } from "@/lib/types";
import { useWorkspace } from "@/lib/workspace-context";

const PAGE_SIZE = 10;

export default function NotificationsPage() {
  const { showUndo } = useWorkspace();
  const [prefs, setPrefs] = useState<AlertPreferences>(SAMPLE_ALERT_PREFS);
  const [items, setItems] = useState<AlertEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [isSample, setIsSample] = useState(true);
  const [feedback, setFeedback] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    Promise.all([
      fetchAlertPreferences(),
      fetchAlerts({ limit: PAGE_SIZE, offset }),
    ]).then(([p, list]) => {
      if (!active) return;
      setPrefs(p);
      setItems(list.items);
      setTotal(list.total);
      setIsSample(Boolean(p.is_sample || list.is_sample));
    });
    return () => {
      active = false;
    };
  }, [offset]);

  const handleSavePrefs = async () => {
    const res = await saveAlertPreferences({
      enabled: prefs.enabled,
      topic_good_postings: prefs.topic_good_postings,
      topic_discovery_issue: prefs.topic_discovery_issue,
      topic_tracked_closed: prefs.topic_tracked_closed,
      email_frequency: prefs.email_frequency,
      quiet_start_hour: prefs.quiet_start_hour,
      quiet_end_hour: prefs.quiet_end_hour,
      timezone: prefs.timezone,
    });
    setFeedback(
      res.ok
        ? "Notification preferences saved."
        : "Preferences updated for this view. Connect the backend API to persist them.",
    );
  };

  const handleMarkOne = async (item: AlertEntry) => {
    const prev = [...items];
    const now = new Date().toISOString();
    setItems((list) =>
      list.map((x) => (x.id === item.id ? { ...x, done_at: now } : x)),
    );
    await markAlertDone(item.id);
    showUndo(`Marked "${item.title}" as done.`, () => setItems(prev));
  };

  const handleMarkAll = async () => {
    const prev = [...items];
    const now = new Date().toISOString();
    setItems((list) => list.map((x) => ({ ...x, done_at: x.done_at ?? now })));
    await markAllAlertsDone();
    showUndo("Marked all notifications as done.", () => setItems(prev));
  };

  const hasMore = offset + items.length < total;

  return (
    <AppShell
      title="Notifications"
      description="Silence is the default. Turn on only the updates that are worth your attention."
      isSample={isSample}
      primaryAction={
        <Button type="button" size="sm" onClick={handleSavePrefs}>
          <Save className="mr-1.5 h-4 w-4" aria-hidden={true} />
          Save preferences
        </Button>
      }
    >
      {feedback && (
        <p role="status" aria-live="polite" className="text-sm font-medium text-foreground">
          {feedback}
        </p>
      )}

      {/* Preferences (Items 1, 2, 3) */}
      <Card>
        <CardHeader>
          <CardTitle className="text-base">What you hear about</CardTitle>
        </CardHeader>
        <CardContent className="space-y-5">
          <div className="flex items-start justify-between gap-4 rounded-md border border-border bg-muted/50 p-3">
            <div className="space-y-1">
              <Label htmlFor="alerts-master-toggle" className="text-sm font-medium">
                Enable notifications
              </Label>
              <p className="text-sm text-muted-foreground">
                {prefs.enabled
                  ? "Notifications are on for the topics selected below."
                  : "Notifications are off. Silence is the default, and you can check Hireex whenever you prefer."}
              </p>
            </div>
            <Switch
              id="alerts-master-toggle"
              checked={prefs.enabled}
              onCheckedChange={(v) =>
                setPrefs((p) => ({ ...p, enabled: Boolean(v) }))
              }
            />
          </div>

          {prefs.enabled && (
            <div className="space-y-5">
              <div className="space-y-3">
                <h2 className="text-sm font-semibold text-foreground">Topics</h2>
                <div className="flex items-center justify-between rounded-md border border-border px-3 py-2.5">
                  <div>
                    <Label htmlFor="topic-good-postings" className="text-sm">
                      New postings that fit well
                    </Label>
                    <p className="text-xs text-muted-foreground">
                      Sent as one calm summary, never one message per posting.
                    </p>
                  </div>
                  <Switch
                    id="topic-good-postings"
                    checked={prefs.topic_good_postings}
                    onCheckedChange={(v) =>
                      setPrefs((p) => ({
                        ...p,
                        topic_good_postings: Boolean(v),
                      }))
                    }
                  />
                </div>

                <div className="flex items-center justify-between rounded-md border border-border px-3 py-2.5">
                  <div>
                    <Label htmlFor="topic-discovery-issue" className="text-sm">
                      Background discovery needs attention
                    </Label>
                    <p className="text-xs text-muted-foreground">
                      Sent once per problem, with plain steps on what to do.
                    </p>
                  </div>
                  <Switch
                    id="topic-discovery-issue"
                    checked={prefs.topic_discovery_issue}
                    onCheckedChange={(v) =>
                      setPrefs((p) => ({
                        ...p,
                        topic_discovery_issue: Boolean(v),
                      }))
                    }
                  />
                </div>

                <div className="flex items-center justify-between rounded-md border border-border px-3 py-2.5">
                  <div>
                    <Label htmlFor="topic-tracked-closed" className="text-sm">
                      Tracked posting no longer available
                    </Label>
                    <p className="text-xs text-muted-foreground">
                      Lets you know calmly when a posting you saved is closed.
                    </p>
                  </div>
                  <Switch
                    id="topic-tracked-closed"
                    checked={prefs.topic_tracked_closed}
                    onCheckedChange={(v) =>
                      setPrefs((p) => ({
                        ...p,
                        topic_tracked_closed: Boolean(v),
                      }))
                    }
                  />
                </div>
              </div>

              <div className="space-y-3 border-t border-border pt-4">
                <h2 className="text-sm font-semibold text-foreground">
                  Optional e-mail summary and quiet hours
                </h2>
                {!prefs.mail_configured_by_operator && (
                  <p className="text-sm text-muted-foreground">
                    Outgoing mail is not configured by the operator on this
                    server, so updates stay in the app list below.
                  </p>
                )}

                <div className="grid gap-4 sm:grid-cols-3">
                  <div className="space-y-1.5">
                    <Label htmlFor="email-frequency-select">
                      E-mail summary frequency
                    </Label>
                    <select
                      id="email-frequency-select"
                      value={prefs.email_frequency}
                      onChange={(e) =>
                        setPrefs((p) => ({
                          ...p,
                          email_frequency: e.target.value as EmailFrequency,
                        }))
                      }
                      className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground"
                    >
                      <option value="never">Never (in-app only)</option>
                      <option value="daily">Daily summary</option>
                      <option value="weekly">Weekly summary</option>
                    </select>
                  </div>

                  <div className="space-y-1.5">
                    <Label htmlFor="quiet-start-hour">
                      Quiet hours start (0-23)
                    </Label>
                    <Input
                      id="quiet-start-hour"
                      type="number"
                      min={0}
                      max={23}
                      value={prefs.quiet_start_hour}
                      onChange={(e) =>
                        setPrefs((p) => ({
                          ...p,
                          quiet_start_hour: Number(e.target.value) || 0,
                        }))
                      }
                    />
                  </div>

                  <div className="space-y-1.5">
                    <Label htmlFor="quiet-end-hour">Quiet hours end (0-23)</Label>
                    <Input
                      id="quiet-end-hour"
                      type="number"
                      min={0}
                      max={23}
                      value={prefs.quiet_end_hour}
                      onChange={(e) =>
                        setPrefs((p) => ({
                          ...p,
                          quiet_end_hour: Number(e.target.value) || 0,
                        }))
                      }
                    />
                  </div>
                </div>
              </div>
            </div>
          )}
        </CardContent>
      </Card>

      {/* In-app list newest first with paging, mark one done, mark all done (Item 4) */}
      <Card>
        <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 space-y-0">
          <CardTitle className="text-base">Recent updates</CardTitle>
          {items.length > 0 && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={handleMarkAll}
            >
              <CheckCheck className="mr-1.5 h-4 w-4" aria-hidden={true} />
              Mark all done
            </Button>
          )}
        </CardHeader>
        <CardContent className="space-y-3">
          {items.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              Nothing in your list right now.
            </p>
          ) : (
            items.map((item) => (
              <div
                key={item.id}
                className="flex flex-wrap items-start justify-between gap-3 rounded-md border border-border p-3 text-sm"
              >
                <div className="min-w-0 flex-1 space-y-1">
                  <p className="font-medium text-foreground">{item.title}</p>
                  <p className="text-muted-foreground">{item.body}</p>
                  <p className="text-xs text-muted-foreground">
                    {item.created_at}
                    {item.done_at ? " · Done" : ""}
                  </p>
                </div>

                <div className="flex items-center gap-2">
                  <Link
                    href={item.target_path}
                    className={buttonVariants({ variant: "outline", size: "sm" })}
                  >
                    Open
                    <ArrowRight className="ml-1 h-3.5 w-3.5" aria-hidden={true} />
                  </Link>
                  {!item.done_at && (
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => handleMarkOne(item)}
                    >
                      <Check className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                      Mark done
                    </Button>
                  )}
                </div>
              </div>
            ))
          )}

          <div className="flex items-center justify-between pt-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={offset === 0}
              onClick={() => setOffset((o) => Math.max(0, o - PAGE_SIZE))}
            >
              <ChevronLeft className="mr-1 h-4 w-4" aria-hidden={true} />
              Previous
            </Button>
            <span className="text-xs text-muted-foreground">
              Showing {items.length} of {total}
            </span>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={!hasMore}
              onClick={() => setOffset((o) => o + PAGE_SIZE)}
            >
              Next
              <ChevronRight className="ml-1 h-4 w-4" aria-hidden={true} />
            </Button>
          </div>
        </CardContent>
      </Card>
    </AppShell>
  );
}
