"use client";

import React, { useState } from "react";
import {
  Activity,
  Copy,
  Lock,
  Play,
  Shield,
  Trash2,
  Undo2,
  UserCheck,
  UserMinus,
  UserPlus,
  Users,
} from "lucide-react";

import { StatusPill } from "@/components/operator/status-pill";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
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
  changeOperatorUserRole,
  createOperatorInvite,
  deactivateOperatorUser,
  fetchUserPipelineOverview,
  reactivateOperatorUser,
  scheduleOperatorUserDelete,
  startAdminDiscoveryForUser,
  undoOperatorUserDelete,
  withdrawOperatorInvite,
  type OperatorInviteRow,
  type OperatorUserRow,
  type UserPipelineOverview,
} from "@/lib/operator-client";

interface UsersAndPipelineSectionProps {
  users: OperatorUserRow[];
  invites: OperatorInviteRow[];
  mailConfigured: boolean;
  onRefresh: () => Promise<void>;
  onAddLocalInvite: (invite: OperatorInviteRow) => void;
  onMessage: (msg: string) => void;
}

export function UsersAndPipelineSection({
  users,
  invites,
  mailConfigured,
  onRefresh,
  onAddLocalInvite,
  onMessage,
}: UsersAndPipelineSectionProps) {
  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteHours, setInviteHours] = useState("168");
  const [sendByEmail, setSendByEmail] = useState(false);

  const [selectedPipeline, setSelectedPipeline] =
    useState<UserPipelineOverview | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<OperatorUserRow | null>(null);
  const [deleteConfirmEmail, setDeleteConfirmEmail] = useState("");
  const [deleteUndoSeconds, setDeleteUndoSeconds] = useState("300");

  const handleCreateInvite = async (e: React.FormEvent) => {
    e.preventDefault();
    const clean = inviteEmail.trim().toLowerCase();
    if (!clean || !clean.includes("@")) {
      onMessage("Enter a valid email address before creating an invite.");
      return;
    }
    const res = await createOperatorInvite(clean, {
      expires_in_hours: Math.max(1, Number(inviteHours) || 168),
      send_email: mailConfigured && sendByEmail,
    });
    if (res.ok && res.invite) {
      setInviteEmail("");
      onMessage(
        res.invite.sent_via_email
          ? `Invitation link created and emailed to ${clean}.`
          : `Copyable invitation link created for ${clean}.`,
      );
      await onRefresh();
    } else {
      const localInvite: OperatorInviteRow = {
        id: `inv-${Date.now()}`,
        email: clean,
        status: "pending",
        invite_url: `http://localhost:3000/welcome?invite=preview-${Date.now()}`,
        sent_via_email: false,
        expires_at: new Date(
          Date.now() + (Math.max(1, Number(inviteHours) || 168) * 3600 * 1000),
        ).toISOString(),
        created_at: new Date().toISOString(),
        withdrawn_at: null,
      };
      onAddLocalInvite(localInvite);
      setInviteEmail("");
      onMessage(
        res.detail ||
          `Added ${clean} in preview mode. Connect as an administrator to create live invites.`,
      );
    }
  };

  const handleCopyLink = async (url: string) => {
    try {
      await navigator.clipboard.writeText(url);
      onMessage("Invite link copied to clipboard.");
    } catch {
      onMessage(`Copy invite link: ${url}`);
    }
  };

  const handleWithdrawInvite = async (inv: OperatorInviteRow) => {
    const res = await withdrawOperatorInvite(inv.id);
    if (res.ok) {
      onMessage(`Withdrew invitation for ${inv.email}.`);
      await onRefresh();
    } else {
      onMessage(res.detail || "Could not withdraw invitation.");
    }
  };

  const handleInspectPipeline = async (u: OperatorUserRow) => {
    const data = await fetchUserPipelineOverview(u.id);
    setSelectedPipeline(data);
  };

  const handleRunDiscoveryForUser = async (userId: string) => {
    const res = await startAdminDiscoveryForUser(userId);
    if (res.ok) {
      onMessage(res.message || "Queued collect-only discovery run.");
      const updated = await fetchUserPipelineOverview(userId);
      setSelectedPipeline(updated);
      await onRefresh();
    } else {
      onMessage(res.detail || "Could not start discovery for this user.");
    }
  };

  const handleRoleToggle = async (u: OperatorUserRow) => {
    const nextRole = u.role === "admin" ? "user" : "admin";
    const res = await changeOperatorUserRole(u.id, nextRole);
    if (res.ok) {
      onMessage(res.message || `Updated role for ${u.email}.`);
      await onRefresh();
    } else {
      onMessage(res.detail || "Could not update user role.");
    }
  };

  const handleDeactivateToggle = async (u: OperatorUserRow) => {
    const res =
      u.state === "deactivated"
        ? await reactivateOperatorUser(u.id)
        : await deactivateOperatorUser(u.id);
    if (res.ok) {
      onMessage(res.message || `Updated account state for ${u.email}.`);
      await onRefresh();
    } else {
      onMessage(res.detail || "Could not change user state.");
    }
  };

  const handleConfirmDelete = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!deleteTarget) return;
    const res = await scheduleOperatorUserDelete(
      deleteTarget.id,
      deleteConfirmEmail.trim(),
      Math.max(1, Number(deleteUndoSeconds) || 300),
    );
    if (res.ok) {
      onMessage(res.message || `Scheduled removal for ${deleteTarget.email}.`);
      setDeleteTarget(null);
      setDeleteConfirmEmail("");
      await onRefresh();
    } else {
      onMessage(res.detail || "Could not schedule removal.");
    }
  };

  const handleUndoDelete = async (u: OperatorUserRow) => {
    const res = await undoOperatorUserDelete(u.id);
    if (res.ok) {
      onMessage(res.message || `Undid removal for ${u.email}.`);
      await onRefresh();
    } else {
      onMessage(res.detail || "Could not undo removal.");
    }
  };

  return (
    <div className="space-y-6">
      {/* Section 3: Users & Invitations */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <Users className="h-4 w-4 text-primary" aria-hidden={true} />
            Users &amp; invitations
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-5 text-sm">
          <p className="flex items-center gap-2 rounded-md bg-muted px-3 py-2 text-sm text-muted-foreground">
            <Lock className="h-4 w-4 shrink-0 text-primary" aria-hidden={true} />
            <span>
              Isolation: every user sees only their own profile, applications,
              notes, and settings. Operators see counts, statuses, sanitized
              errors, and timestamps only.
            </span>
          </p>

          <form
            onSubmit={handleCreateInvite}
            className="flex flex-wrap items-end gap-3"
          >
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
            <div className="w-32 space-y-1.5">
              <Label htmlFor="operator-invite-hours">Expires (hours)</Label>
              <Input
                id="operator-invite-hours"
                type="number"
                min={1}
                max={720}
                value={inviteHours}
                onChange={(e) => setInviteHours(e.target.value)}
              />
            </div>
            {mailConfigured && (
              <div className="flex items-center gap-2 pb-2">
                <Checkbox
                  id="operator-invite-send-mail"
                  checked={sendByEmail}
                  onCheckedChange={(v) => setSendByEmail(Boolean(v))}
                />
                <Label htmlFor="operator-invite-send-mail" className="text-xs">
                  Send by email
                </Label>
              </div>
            )}
            <Button type="submit" size="sm">
              <UserPlus className="mr-1.5 h-4 w-4" aria-hidden={true} />
              Invite user
            </Button>
          </form>

          {invites.length > 0 && (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Invited email</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Expires</TableHead>
                  <TableHead className="text-right">Action</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {invites.map((inv) => (
                  <TableRow key={inv.id}>
                    <TableCell className="font-medium">{inv.email}</TableCell>
                    <TableCell>
                      <StatusPill label={inv.status} tone="neutral" />
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {inv.expires_at ?? "—"}
                    </TableCell>
                    <TableCell className="text-right">
                      <div className="flex justify-end gap-1.5">
                        {inv.invite_url && (
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() => void handleCopyLink(inv.invite_url!)}
                          >
                            <Copy className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                            Copy link
                          </Button>
                        )}
                        {inv.status === "pending" && (
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            onClick={() => void handleWithdrawInvite(inv)}
                          >
                            <Trash2 className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                            Withdraw
                          </Button>
                        )}
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}

          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>User</TableHead>
                <TableHead>Role &amp; state</TableHead>
                <TableHead>Activity counts</TableHead>
                <TableHead>Last seen</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {users.length === 0 ? (
                <TableRow>
                  <TableCell
                    colSpan={5}
                    className="text-center text-sm text-muted-foreground"
                  >
                    No user accounts recorded yet.
                  </TableCell>
                </TableRow>
              ) : (
                users.map((u) => (
                  <TableRow key={u.id}>
                    <TableCell>
                      <div className="font-medium text-foreground">{u.email}</div>
                      <p className="text-xs text-muted-foreground">
                        {u.status_explanation}
                      </p>
                    </TableCell>
                    <TableCell>
                      <div className="flex flex-wrap gap-1.5">
                        <StatusPill label={u.role} tone="neutral" />
                        <StatusPill label={u.state} tone="neutral" />
                      </div>
                      {u.is_last_admin && (
                        <p className="mt-1 text-xs text-muted-foreground">
                          Last active admin (protected).
                        </p>
                      )}
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      Found {u.counts.postings_found} · Scored{" "}
                      {u.counts.postings_scored} · Tracked{" "}
                      {u.counts.postings_tracked} · Runs{" "}
                      {u.counts.discovery_runs}
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {u.last_seen_at ?? "Never"}
                    </TableCell>
                    <TableCell className="text-right">
                      <div className="flex flex-wrap justify-end gap-1.5">
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          onClick={() => void handleInspectPipeline(u)}
                        >
                          <Activity className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                          Pipeline
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          disabled={u.is_last_admin && u.role === "admin"}
                          onClick={() => void handleRoleToggle(u)}
                        >
                          <Shield className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                          {u.role === "admin" ? "Make user" : "Make admin"}
                        </Button>
                        {u.state !== "pending_delete" && (
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            disabled={u.is_last_admin && u.state === "active"}
                            onClick={() => void handleDeactivateToggle(u)}
                          >
                            {u.state === "deactivated" ? (
                              <>
                                <UserCheck className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                                Reactivate
                              </>
                            ) : (
                              <>
                                <UserMinus className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                                Deactivate
                              </>
                            )}
                          </Button>
                        )}
                        {u.state === "pending_delete" ? (
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() => void handleUndoDelete(u)}
                          >
                            <Undo2 className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                            Undo removal
                          </Button>
                        ) : (
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            disabled={u.is_last_admin}
                            onClick={() => {
                              setDeleteTarget(u);
                              setDeleteConfirmEmail("");
                            }}
                          >
                            <Trash2 className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                            Delete
                          </Button>
                        )}
                      </div>
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>

          {deleteTarget && (
            <form
              onSubmit={handleConfirmDelete}
              className="space-y-3 rounded-md border border-border bg-muted/40 p-4"
            >
              <p className="font-medium text-foreground">
                Confirm removal of {deleteTarget.email}
              </p>
              <p className="text-xs text-muted-foreground">
                Scheduling removal blocks sign-in and pauses scheduled jobs
                immediately. Once the undo period finishes, the user account, CV
                files, profile, notes, scores, alerts, and run history are
                permanently removed.
              </p>
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="space-y-1.5">
                  <Label htmlFor="delete-confirm-email">
                    Type {deleteTarget.email} to confirm
                  </Label>
                  <Input
                    id="delete-confirm-email"
                    value={deleteConfirmEmail}
                    onChange={(e) => setDeleteConfirmEmail(e.target.value)}
                    placeholder={deleteTarget.email}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="delete-undo-seconds">Undo window (seconds)</Label>
                  <Input
                    id="delete-undo-seconds"
                    type="number"
                    min={1}
                    max={2592000}
                    value={deleteUndoSeconds}
                    onChange={(e) => setDeleteUndoSeconds(e.target.value)}
                  />
                </div>
              </div>
              <div className="flex gap-2">
                <Button type="submit" size="sm">
                  Schedule removal
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => setDeleteTarget(null)}
                >
                  Cancel
                </Button>
              </div>
            </form>
          )}
        </CardContent>
      </Card>

      {/* Section 4: Per-user pipeline overview */}
      {selectedPipeline && (
        <Card>
          <CardHeader className="flex flex-row items-center justify-between gap-3">
            <CardTitle className="flex items-center gap-2 text-base">
              <Activity className="h-4 w-4 text-primary" aria-hidden={true} />
              Pipeline overview: {selectedPipeline.email}
            </CardTitle>
            <StatusPill label={selectedPipeline.state} tone="neutral" />
          </CardHeader>
          <CardContent className="space-y-4 text-sm">
            <p className="text-muted-foreground">
              {selectedPipeline.status_explanation}
            </p>

            <dl className="grid gap-3 rounded-md border border-border bg-muted/40 p-3 sm:grid-cols-4">
              <div>
                <dt className="text-xs text-muted-foreground">Postings found</dt>
                <dd className="font-medium text-foreground">
                  {selectedPipeline.counts.postings_found}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-muted-foreground">Postings scored</dt>
                <dd className="font-medium text-foreground">
                  {selectedPipeline.counts.postings_scored}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-muted-foreground">Tracked roles</dt>
                <dd className="font-medium text-foreground">
                  {selectedPipeline.counts.postings_tracked}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-muted-foreground">Discovery runs</dt>
                <dd className="font-medium text-foreground">
                  {selectedPipeline.counts.discovery_runs}
                </dd>
              </div>
            </dl>

            {selectedPipeline.last_attempt ? (
              <div className="rounded-md border border-border p-3 text-xs">
                <p className="font-medium text-foreground">
                  Last attempt: {selectedPipeline.last_attempt.phase} (
                  {selectedPipeline.last_attempt.duration_seconds}s)
                </p>
                <p className="mt-1 text-muted-foreground">
                  Started: {selectedPipeline.last_attempt.started_at ?? "Queued"}{" "}
                  · Outcome: {selectedPipeline.last_attempt.outcome_reason}
                </p>
              </div>
            ) : (
              <p className="text-xs text-muted-foreground">
                No discovery attempts recorded for this user yet.
              </p>
            )}

            {selectedPipeline.can_admin_run_discovery ? (
              <div className="flex flex-wrap items-center gap-3">
                <Button
                  type="button"
                  size="sm"
                  onClick={() =>
                    void handleRunDiscoveryForUser(selectedPipeline.user_id)
                  }
                >
                  <Play className="mr-1.5 h-4 w-4" aria-hidden={true} />
                  Run discovery for this user
                </Button>
                <span className="text-xs text-muted-foreground">
                  Collects public postings without scoring; scoring runs later on
                  the user&apos;s own action or schedule.
                </span>
              </div>
            ) : (
              <p className="rounded-md border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
                {selectedPipeline.admin_run_blocked_reason}
              </p>
            )}

            <div className="space-y-1.5">
              <p className="text-xs font-medium text-foreground">
                Recent errors ({selectedPipeline.recent_errors.length})
              </p>
              {selectedPipeline.recent_errors.length === 0 ? (
                <p className="text-xs text-muted-foreground">
                  No recent errors recorded for this user.
                </p>
              ) : (
                <ul className="space-y-1.5 text-xs">
                  {selectedPipeline.recent_errors.map((err, idx) => (
                    <li
                      key={`uerr-${idx}`}
                      className="flex flex-wrap items-center gap-2 text-muted-foreground"
                    >
                      <StatusPill label={err.category} tone="warning" />
                      <span>{err.occurred_at ?? "—"}</span>
                      <span className="text-foreground">{err.reason}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
