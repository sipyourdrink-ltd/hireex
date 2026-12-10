"use client";

import React, { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { ExternalLink } from "lucide-react";

import { AppShell } from "@/components/app-shell";
import { buttonVariants } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  fetchJobs,
  getActionLabel,
  getSourceAttribution,
  postJobAction,
} from "@/lib/api-client";
import type { JobRow, UserAction } from "@/lib/types";
import { useWorkspace } from "@/lib/workspace-context";

const STATUS_GROUPS: { key: UserAction; label: string }[] = [
  { key: "next", label: "Shortlisted" },
  { key: "applied", label: "Applied" },
  { key: "interview", label: "Interviewing" },
  { key: "offer", label: "Offer" },
  { key: "rejected", label: "Closed" },
  { key: "skipped", label: "Skipped" },
];

export default function ApplicationsPage() {
  const { jobOverrides, updateJobOverride, replaceJobOverrides, showUndo } =
    useWorkspace();

  const [jobs, setJobs] = useState<JobRow[]>([]);
  const [isSample, setIsSample] = useState(true);
  const [activeTab, setActiveTab] = useState<string>("applied");

  useEffect(() => {
    let active = true;
    fetchJobs().then((res) => {
      if (!active) return;
      setJobs(res.items);
      setIsSample(Boolean(res.is_sample));
    });
    return () => {
      active = false;
    };
  }, []);

  const merged = useMemo(() => {
    return jobs.map((j) => {
      const ov = jobOverrides[j.id];
      if (!ov) return j;
      return {
        ...j,
        user_action:
          ov.user_action !== undefined ? ov.user_action : j.user_action,
        user_action_reason:
          ov.user_action_reason !== undefined
            ? ov.user_action_reason
            : j.user_action_reason,
      };
    });
  }, [jobs, jobOverrides]);

  const handleStatusChange = async (job: JobRow, nextStatus: UserAction) => {
    const prev = { ...jobOverrides };
    updateJobOverride(job.id, { user_action: nextStatus });
    await postJobAction(job.id, nextStatus, job.user_action_reason);
    showUndo(
      `Moved "${job.role_title}" to ${getActionLabel(nextStatus)}.`,
      () => replaceJobOverrides(prev),
    );
  };

  return (
    <AppShell
      title="Applications"
      description="See where each tracked posting stands, in one calm view."
      isSample={isSample}
      primaryAction={
        <Link
          href="/"
          className={buttonVariants({ size: "sm", variant: "outline" })}
        >
          Browse postings
        </Link>
      }
    >
      <Tabs value={activeTab} onValueChange={setActiveTab}>
        <TabsList className="flex flex-wrap">
          {STATUS_GROUPS.map((g) => (
            <TabsTrigger key={g.key} value={g.key}>
              {g.label}
            </TabsTrigger>
          ))}
        </TabsList>

        {STATUS_GROUPS.map((g) => {
          const items = merged.filter((j) => j.user_action === g.key);
          return (
            <TabsContent key={g.key} value={g.key} className="mt-4 space-y-3">
              {items.length === 0 ? (
                <Card>
                  <CardContent className="hx-card-pad text-sm text-muted-foreground">
                    Nothing in {g.label.toLowerCase()} yet. Mark any posting on
                    the Postings screen to track it here.
                  </CardContent>
                </Card>
              ) : (
                items.map((job) => {
                  const attr = getSourceAttribution(job.source, job.url);
                  return (
                    <Card key={job.id}>
                      <CardHeader className="pb-2">
                        <div className="flex flex-wrap items-start justify-between gap-2">
                          <div>
                            <CardTitle className="text-base">
                              {job.role_title}
                            </CardTitle>
                            <p className="text-sm text-muted-foreground">
                              {job.company_title}
                              {job.role_location
                                ? ` · ${job.role_location}`
                                : ""}
                            </p>
                          </div>
                          {job.url && (
                            <a
                              href={job.url}
                              target="_blank"
                              rel={attr.rel}
                              className={buttonVariants({
                                variant: "outline",
                                size: "sm",
                              })}
                            >
                              Original posting ({attr.label})
                              <ExternalLink
                                className="ml-1.5 h-3.5 w-3.5"
                                aria-hidden={true}
                              />
                            </a>
                          )}
                        </div>
                      </CardHeader>
                      <CardContent className="space-y-3 text-sm">
                        {job.user_action_reason && (
                          <p className="rounded-md bg-muted px-3 py-2 text-muted-foreground">
                            Note: {job.user_action_reason}
                          </p>
                        )}
                        <div className="flex flex-wrap items-center gap-2">
                          <label
                            htmlFor={`app-status-${job.id}`}
                            className="text-xs text-muted-foreground"
                          >
                            Move to:
                          </label>
                          <select
                            id={`app-status-${job.id}`}
                            value={job.user_action ?? "next"}
                            onChange={(e) =>
                              handleStatusChange(
                                job,
                                e.target.value as UserAction,
                              )
                            }
                            className="h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
                          >
                            {STATUS_GROUPS.map((opt) => (
                              <option key={opt.key} value={opt.key}>
                                {opt.label}
                              </option>
                            ))}
                          </select>
                        </div>
                      </CardContent>
                    </Card>
                  );
                })
              )}
            </TabsContent>
          );
        })}
      </Tabs>
    </AppShell>
  );
}
