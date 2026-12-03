"use client";

import React, { useEffect, useState } from "react";
import { Download, Shield, Trash2 } from "lucide-react";

import { AppShell } from "@/components/app-shell";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  deleteAllUserData,
  exportAllUserData,
  fetchDiscoveryAttempts,
  fetchProfile,
  fetchSources,
} from "@/lib/api-client";
import {
  SAMPLE_USER_VISIBILITY,
  fetchUserOperatorVisibility,
  type UserOperatorVisibility,
} from "@/lib/operator-client";
import { SAMPLE_SOURCES } from "@/lib/sample-data";
import type { SourceDescriptor } from "@/lib/types";
import { useWorkspace } from "@/lib/workspace-context";

export default function DataPrivacyPage() {
  const {
    enabledSources,
    followedCompanies,
    keywords,
    jobOverrides,
    localModel,
    aiKeyConfigured,
    tavilyOptedIn,
    tavilyKeyConfigured,
    clearAllLocalData,
  } = useWorkspace();

  const [sources, setSources] = useState<SourceDescriptor[]>(SAMPLE_SOURCES);
  const [operatorVisibility, setOperatorVisibility] =
    useState<UserOperatorVisibility>(SAMPLE_USER_VISIBILITY);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [exportPreview, setExportPreview] = useState<string | null>(null);
  const [deleteConfirm, setDeleteConfirm] = useState("");
  const [deleting, setDeleting] = useState(false);

  useEffect(() => {
    let active = true;
    Promise.all([fetchSources(), fetchUserOperatorVisibility()]).then(
      ([srcRes, visRes]) => {
        if (!active) return;
        setSources(srcRes.sources);
        setOperatorVisibility(visRes);
      },
    );
    return () => {
      active = false;
    };
  }, []);

  const activeBoards = sources.filter(
    (s) => enabledSources[s.name],
  ).map((s) => s.label);

  const outsideServices = [
    ...activeBoards.map((board) => ({
      service: board,
      purpose: "Public job board feed",
      sent: "Your search keywords and HTTP request headers (no CV, profile, or notes).",
    })),
    ...(aiKeyConfigured
      ? [
          {
            service: "OpenRouter (your own API key)",
            purpose: "Optional AI fit scoring / structuring",
            sent: "Profile summary and posting text when you request scoring; only posting text for field structuring.",
          },
        ]
      : []),
    ...(localModel.enabled && localModel.model
      ? [
          {
            service: `Local model (${localModel.base_url})`,
            purpose: "On-device AI scoring / structuring",
            sent: "Stays on your local network / computer.",
          },
        ]
      : []),
    ...(tavilyOptedIn && tavilyKeyConfigured
      ? [
          {
            service: "Tavily (your own API key, opted in)",
            purpose: "Optional web search",
            sent: "Search queries only (may be used to train Tavily models). No CV, profile, or notes.",
          },
        ]
      : []),
  ];

  const handleExport = async () => {
    const serverExport = await exportAllUserData();
    let bundle: Record<string, unknown>;
    if (serverExport.ok) {
      bundle = {
        ...serverExport.data,
        browser_workspace: {
          followed_companies: followedCompanies,
          keywords,
          enabled_sources: enabledSources,
          application_tracking: jobOverrides,
        },
      };
    } else {
      const [profileRes, attemptsRes] = await Promise.all([
        fetchProfile(),
        fetchDiscoveryAttempts({ limit: 50, offset: 0 }),
      ]);
      bundle = {
        exported_at: new Date().toISOString(),
        product: "Hireex",
        is_sample_fallback: true,
        profile: profileRes.profile,
        followed_companies: followedCompanies,
        keywords,
        enabled_sources: enabledSources,
        application_tracking: jobOverrides,
        discovery_attempts: attemptsRes.items,
      };
    }
    const json = JSON.stringify(bundle, null, 2);
    setExportPreview(json);

    try {
      const blob = new Blob([json], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "hireex-export.json";
      a.click();
      URL.revokeObjectURL(url);
    } catch {
      // jsdom / restricted environments still see the preview below.
    }
    setStatusMessage(
      serverExport.ok
        ? "Full server and workspace export generated (profile, CV, settings, discovery attempts, job actions, alerts, and posting fields)."
        : "Backend API is offline; exported this browser's local workspace and sample data.",
    );
  };

  const handleDeleteAll = async () => {
    if (deleteConfirm.trim() !== "DELETE") {
      setStatusMessage('Type "DELETE" in the confirmation box to delete all your data.');
      return;
    }
    setDeleting(true);
    const res = await deleteAllUserData("DELETE");
    clearAllLocalData();
    setExportPreview(null);
    setDeleteConfirm("");
    setDeleting(false);
    setStatusMessage(
      res.ok
        ? "All server data (profile, CV, settings, keys, discovery attempts, job actions, alerts, and posting fields) and local browser data have been deleted."
        : "Backend API could not be reached; cleared local browser data only. Re-run once the API is connected to erase server records.",
    );
  };

  return (
    <AppShell
      title="Data & Privacy"
      description="Export everything, delete everything, and see exactly which outside services received data."
      primaryAction={
        <Button type="button" size="sm" onClick={handleExport}>
          <Download className="mr-1.5 h-4 w-4" aria-hidden={true} />
          Export all data
        </Button>
      }
    >
      {statusMessage && (
        <p role="status" aria-live="polite" className="text-sm font-medium text-foreground">
          {statusMessage}
        </p>
      )}

      {/* Transparency log: outside services */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <Shield className="h-4 w-4 text-primary" aria-hidden={true} />
            Outside services currently enabled
          </CardTitle>
        </CardHeader>
        <CardContent>
          {outsideServices.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              No outside services are enabled. Nothing leaves your computer.
            </p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Service</TableHead>
                  <TableHead>Purpose</TableHead>
                  <TableHead>What is sent</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {outsideServices.map((row) => (
                  <TableRow key={row.service}>
                    <TableCell className="font-medium">{row.service}</TableCell>
                    <TableCell>{row.purpose}</TableCell>
                    <TableCell className="text-muted-foreground">
                      {row.sent}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      {/* Plain-language operator visibility disclosure (Admin Section 3.6 & 4.3) */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <Shield className="h-4 w-4 text-primary" aria-hidden={true} />
            What your server operator can see
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4 text-sm">
          <p className="text-muted-foreground">{operatorVisibility.summary}</p>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-1.5 rounded-md border border-border p-3">
              <p className="font-medium text-foreground">Visible to operator</p>
              <ul className="list-disc space-y-1 pl-4 text-xs text-muted-foreground">
                {operatorVisibility.visible_to_operator.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            </div>
            <div className="space-y-1.5 rounded-md border border-border p-3">
              <p className="font-medium text-foreground">Never visible to operator</p>
              <ul className="list-disc space-y-1 pl-4 text-xs text-muted-foreground">
                {operatorVisibility.never_visible_to_operator.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            </div>
          </div>
          {operatorVisibility.admin_started_runs.length > 0 && (
            <div className="space-y-1 rounded-md border border-border bg-muted/40 p-3 text-xs">
              <p className="font-medium text-foreground">
                Discovery runs started by an administrator
              </p>
              <ul className="space-y-1 text-muted-foreground">
                {operatorVisibility.admin_started_runs.map((run) => (
                  <li key={run.attempt_id}>
                    Started at {run.started_at ?? run.queued_at ?? "—"} · Status:{" "}
                    {run.phase}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </CardContent>
      </Card>

      {/* Export preview + Delete everything */}
      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Export your data</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-sm">
            <p className="text-muted-foreground">
              Download a plain JSON archive of your profile, followed companies,
              application statuses, private notes, and discovery runs. API keys
              are never included in exports.
            </p>
            <Button type="button" variant="outline" size="sm" onClick={handleExport}>
              <Download className="mr-1.5 h-4 w-4" aria-hidden={true} />
              Download JSON export
            </Button>
            {exportPreview && (
              <pre
                aria-label="Export preview"
                className="max-h-48 overflow-auto rounded-md border border-border bg-muted p-3 text-xs"
              >
                {exportPreview}
              </pre>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="text-base">Delete everything</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-sm">
            <p className="text-muted-foreground">
              Permanently deletes your server-side profile, CV files, settings,
              stored API keys, discovery attempts, job actions, notifications,
              posting fields, and this browser&apos;s local data.
            </p>
            <div className="space-y-1.5">
              <Label htmlFor="delete-all-confirm">
                Type DELETE to confirm permanent deletion
              </Label>
              <Input
                id="delete-all-confirm"
                value={deleteConfirm}
                placeholder="DELETE"
                onChange={(e) => setDeleteConfirm(e.target.value)}
              />
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={deleting || deleteConfirm.trim() !== "DELETE"}
              onClick={handleDeleteAll}
            >
              <Trash2 className="mr-1.5 h-4 w-4" aria-hidden={true} />
              Delete all my data
            </Button>
          </CardContent>
        </Card>
      </div>
    </AppShell>
  );
}
