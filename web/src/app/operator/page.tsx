"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  Activity,
  Lock,
  Mail,
  Square,
  Terminal,
  Trash2,
  UserPlus,
} from "lucide-react";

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
  fetchAdminOverview,
  fetchDiscoveryAttempts,
  fetchInvitations,
  fetchOperatorMailHealth,
  inviteUser,
  removeInvitation,
  stopDiscoveryAttempt,
} from "@/lib/api-client";
import {
  SAMPLE_INVITATIONS,
  SAMPLE_MAIL_HEALTH,
  SAMPLE_OPERATOR_OVERVIEW,
} from "@/lib/sample-data";
import type {
  AdminDiscoveryOverview,
  DiscoveryAttempt,
  InvitationRow,
  OperatorMailHealth,
} from "@/lib/types";
import { useWorkspace } from "@/lib/workspace-context";

export default function OperatorPage() {
  const { showUndo } = useWorkspace();
  const [overview, setOverview] = useState<AdminDiscoveryOverview>(
    SAMPLE_OPERATOR_OVERVIEW,
  );
  const [mailHealth, setMailHealth] =
    useState<OperatorMailHealth>(SAMPLE_MAIL_HEALTH);
  const [attempts, setAttempts] = useState<DiscoveryAttempt[]>([]);
  const [invites, setInvites] = useState<InvitationRow[]>(SAMPLE_INVITATIONS);
  const [isSample, setIsSample] = useState(true);
  const [inviteEmail, setInviteEmail] = useState("");
  const [message, setMessage] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    const [ov, mh, att, inv] = await Promise.all([
      fetchAdminOverview(),
      fetchOperatorMailHealth(),
      fetchDiscoveryAttempts({ admin: true, limit: 20, offset: 0 }),
      fetchInvitations(),
    ]);
    setOverview(ov);
    setMailHealth(mh);
    setAttempts(att.items);
    setInvites(inv.items);
    setIsSample(Boolean(ov.is_sample || inv.is_sample));
  }, []);

  useEffect(() => {
    let active = true;
    Promise.all([
      fetchAdminOverview(),
      fetchOperatorMailHealth(),
      fetchDiscoveryAttempts({ admin: true, limit: 20, offset: 0 }),
      fetchInvitations(),
    ]).then(([ov, mh, att, inv]) => {
      if (!active) return;
      setOverview(ov);
      setMailHealth(mh);
      setAttempts(att.items);
      setInvites(inv.items);
      setIsSample(Boolean(ov.is_sample || inv.is_sample));
    });
    return () => {
      active = false;
    };
  }, []);

  const handleInvite = async (e: React.FormEvent) => {
    e.preventDefault();
    const clean = inviteEmail.trim().toLowerCase();
    if (!clean || !clean.includes("@")) {
      setMessage("Enter a valid email address before sending an invite.");
      return;
    }
    const res = await inviteUser(clean);
    if (res.ok) {
      setMessage(`Invitation created for ${clean}.`);
      setInviteEmail("");
      await loadAll();
    } else {
      const localInvite: InvitationRow = {
        id: `inv-${Date.now()}`,
        email: clean,
        status: "pending",
        created_at: new Date().toISOString(),
      };
      setInvites((prev) => [localInvite, ...prev]);
      setInviteEmail("");
      setMessage(
        `Added ${clean} in preview mode. Connect as an administrator to send live invites.`,
      );
    }
  };

  const handleRemoveInvite = async (row: InvitationRow) => {
    const prev = [...invites];
    setInvites((list) => list.filter((x) => x.id !== row.id));
    await removeInvitation(row.id);
    showUndo(`Removed ${row.email}.`, () => setInvites(prev));
  };

  const handleStopAttempt = async (attempt: DiscoveryAttempt) => {
    const res = await stopDiscoveryAttempt(attempt.id, true);
    if (res.ok) {
      setMessage(`Stop requested by administrator for attempt ${attempt.id}.`);
      await loadAll();
    } else {
      setAttempts((prev) =>
        prev.map((a) =>
          a.id === attempt.id
            ? {
                ...a,
                phase: "stopped_by_user",
                stop_actor_role: "admin",
                outcome_reason: "Stopped by administrator.",
              }
            : a,
        ),
      );
      setMessage("Recorded stop by administrator.");
    }
  };

  return (
    <AppShell
      title="Operator console"
      description="Monitor background discovery health across users and manage multi-user access."
      isSample={isSample}
      primaryAction={
        <Button type="button" variant="outline" size="sm" onClick={() => void loadAll()}>
          Refresh status
        </Button>
      }
    >
      {message && (
        <p role="status" aria-live="polite" className="text-sm font-medium text-foreground">
          {message}
        </p>
      )}

      {/* Background discovery health in one sentence + time + logs location (Item 12) */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <Activity className="h-4 w-4 text-primary" aria-hidden={true} />
            Background discovery health
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-sm">
          <p className="font-medium text-foreground">
            {overview.summary}
            {overview.last_failure_at
              ? ` Last failure at ${overview.last_failure_at}.`
              : overview.last_completed_at
                ? ` Last completed at ${overview.last_completed_at}.`
                : ""}
          </p>
          <p className="flex items-center gap-2 text-xs text-muted-foreground">
            <Terminal className="h-3.5 w-3.5 shrink-0" aria-hidden={true} />
            <span>
              Logs location:{" "}
              <code className="rounded bg-muted px-1.5 py-0.5 text-foreground">
                {overview.logs_hint}
              </code>{" "}
              · Active attempts: {overview.active_attempts}
            </span>
          </p>
        </CardContent>
      </Card>

      {/* Outgoing mail health in one sentence + timestamp + logs location (Notifications Item 6) */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <Mail className="h-4 w-4 text-primary" aria-hidden={true} />
            Outgoing mail health
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-sm">
          <p className="font-medium text-foreground">
            {mailHealth.summary}
            {mailHealth.last_attempt_at
              ? ` Last attempt at ${mailHealth.last_attempt_at}.`
              : ""}
          </p>
          <p className="flex items-center gap-2 text-xs text-muted-foreground">
            <Terminal className="h-3.5 w-3.5 shrink-0" aria-hidden={true} />
            <span>
              Logs location:{" "}
              <code className="rounded bg-muted px-1.5 py-0.5 text-foreground">
                {mailHealth.logs_hint}
              </code>
            </span>
          </p>
        </CardContent>
      </Card>

      {/* Multi-user invitations & removal (Item 11) */}
      <Card>
        <CardHeader>
          <CardTitle className="text-base">Multi-user access</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <p className="flex items-center gap-2 rounded-md bg-muted px-3 py-2 text-sm text-muted-foreground">
            <Lock className="h-4 w-4 shrink-0 text-primary" aria-hidden={true} />
            <span>
              Isolation: every user sees only their own profile, applications,
              notes, and settings.
            </span>
          </p>

          <form onSubmit={handleInvite} className="flex flex-wrap items-end gap-3">
            <div className="min-w-60 flex-1 space-y-1.5">
              <Label htmlFor="operator-invite-email">Invite user by email</Label>
              <Input
                id="operator-invite-email"
                type="email"
                value={inviteEmail}
                onChange={(e) => setInviteEmail(e.target.value)}
                placeholder="colleague@example.com"
              />
            </div>
            <Button type="submit" size="sm">
              <UserPlus className="mr-1.5 h-4 w-4" aria-hidden={true} />
              Invite user
            </Button>
          </form>

          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Email</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="text-right">Action</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {invites.length === 0 ? (
                <TableRow>
                  <TableCell
                    colSpan={3}
                    className="text-center text-sm text-muted-foreground"
                  >
                    No users invited yet.
                  </TableCell>
                </TableRow>
              ) : (
                invites.map((inv) => (
                  <TableRow key={inv.id}>
                    <TableCell className="font-medium">{inv.email}</TableCell>
                    <TableCell>{inv.status}</TableCell>
                    <TableCell className="text-right">
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => void handleRemoveInvite(inv)}
                      >
                        <Trash2 className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                        Remove
                      </Button>
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      {/* Cross-user discovery attempts (read-only + stop any attempt, Part A item 8) */}
      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            All users&apos; discovery attempts (read-only)
          </CardTitle>
        </CardHeader>
        <CardContent>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>User</TableHead>
                <TableHead>Started</TableHead>
                <TableHead>Outcome</TableHead>
                <TableHead>Found / New</TableHead>
                <TableHead className="text-right">Control</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {attempts.map((a) => {
                const inflight = a.phase === "queued" || a.phase === "active";
                return (
                  <TableRow key={a.id}>
                    <TableCell className="font-medium">
                      {a.user_email ?? a.user_id}
                    </TableCell>
                    <TableCell>{a.queued_at}</TableCell>
                    <TableCell>{a.phase}</TableCell>
                    <TableCell>
                      {a.postings_found} / {a.postings_new}
                    </TableCell>
                    <TableCell className="text-right">
                      {inflight ? (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          onClick={() => void handleStopAttempt(a)}
                        >
                          <Square className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                          Stop
                        </Button>
                      ) : (
                        <span className="text-xs text-muted-foreground">
                          Read-only
                        </span>
                      )}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
    </AppShell>
  );
}
