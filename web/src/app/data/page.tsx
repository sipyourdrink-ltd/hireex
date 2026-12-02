"use client";

import React, { useState } from "react";
import { Download, Shield, Trash2 } from "lucide-react";

import { AppShell } from "@/components/app-shell";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { fetchDiscoveryAttempts, fetchProfile } from "@/lib/api-client";
import { SAMPLE_SOURCES } from "@/lib/sample-data";
import { useWorkspace } from "@/lib/workspace-context";

export default function DataPrivacyPage() {
  const {
    enabledSources,
    followedCompanies,
    keywords,
    jobOverrides,
    replaceJobOverrides,
    localModel,
    aiKeyConfigured,
    tavilyOptedIn,
    tavilyKeyConfigured,
    clearAllLocalData,
    showUndo,
  } = useWorkspace();

  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [exportPreview, setExportPreview] = useState<string | null>(null);

  const activeBoards = SAMPLE_SOURCES.filter(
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
    const [profileRes, attemptsRes] = await Promise.all([
      fetchProfile(),
      fetchDiscoveryAttempts({ limit: 50, offset: 0 }),
    ]);
    const bundle = {
      exported_at: new Date().toISOString(),
      product: "Hireex",
      profile: profileRes.profile,
      followed_companies: followedCompanies,
      keywords,
      enabled_sources: enabledSources,
      application_tracking: jobOverrides,
      discovery_attempts: attemptsRes.items,
    };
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
    setStatusMessage("Export generated with your profile, tracking notes, and discovery history.");
  };

  const handleDeleteAll = () => {
    const prevOverrides = { ...jobOverrides };
    clearAllLocalData();
    setExportPreview(null);
    setStatusMessage("All local workspace data and saved notes have been cleared.");
    showUndo("Cleared your local Hireex workspace data.", () => {
      replaceJobOverrides(prevOverrides);
    });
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
              Clears your saved profile overrides, private notes, followed
              companies, and stored provider settings in this workspace. You can
              undo immediately from the top bar if you clicked by mistake.
            </p>
            <Button
              type="button"
              variant="outline"
              size="sm"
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
