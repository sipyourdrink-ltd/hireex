import React from "react";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({
  usePathname: () => "/operator",
}));

import DataPrivacyPage from "@/app/data/page";
import DiscoveryPage from "@/app/discovery/page";
import OperatorPage from "@/app/operator/page";
import WelcomePage from "@/app/welcome/page";
import { WorkspaceProvider } from "@/lib/workspace-context";

function renderWithWorkspace(ui: React.ReactElement) {
  return render(<WorkspaceProvider>{ui}</WorkspaceProvider>);
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function jsonResp(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Operator & Admin Console UI (Sections 1-5, lite mode, calm tone, privacy)", () => {
  it("hides multi-user sections in lite mode and shows only model check and background jobs", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url: string) => {
        if (url.endsWith("/admin/operator/context")) {
          return jsonResp({
            mode: "lite",
            lite_mode: true,
            mail_configured: false,
            visible_sections: ["model_check", "jobs"],
          });
        }
        if (url.endsWith("/admin/operator/model-check")) {
          return jsonResp({
            provider: "local",
            model: "llama3.2",
            host: "localhost:11434",
            key_set: false,
            status: "not_checked",
            last_checked_at: null,
            last_check_ok: null,
            last_check_latency_ms: null,
            last_check_reply: null,
            last_check_message: "No operator model check has been run yet.",
          });
        }
        if (url.endsWith("/admin/operator/jobs")) {
          return jsonResp({
            items: [
              {
                task_id: "scheduler_heartbeat",
                scope: "discovery",
                purpose: "Writes a one-minute heartbeat confirming the scheduler is alive.",
                period_seconds: 60,
                enabled: true,
                running: false,
                uses_user_key: false,
                run_now_allowed: true,
                run_now_blocked_reason: null,
                status: "idle",
                status_explanation: "This job is enabled and waiting for its next scheduled run.",
                last_run_at: null,
                last_result: "never",
                last_duration_ms: null,
                next_run_at: "2026-12-03T07:05:00Z",
                next_run_label: "2026-12-03T07:05:00Z",
                recent_runs: [],
              },
              {
                task_id: "user_scheduled_discovery",
                scope: "discovery",
                purpose: "Runs each user's scheduled discovery on their own keys.",
                period_seconds: 60,
                enabled: false,
                running: false,
                uses_user_key: true,
                run_now_allowed: false,
                run_now_blocked_reason:
                  "Follows each user's own schedule because it may use a user's key.",
                status: "disabled",
                status_explanation: "This job is disabled and will not run on schedule.",
                last_run_at: null,
                last_result: "never",
                last_duration_ms: null,
                next_run_at: null,
                next_run_label: "not scheduled",
                recent_runs: [],
              },
            ],
          });
        }
        return jsonResp({}, 404);
      }),
    );

    renderWithWorkspace(<OperatorPage />);

    expect(await screen.findByText(/Running in lite mode/i)).toBeInTheDocument();
    expect(screen.getAllByText(/Operator model check/i).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Background jobs/i).length).toBeGreaterThan(0);

    // Multi-user sections are hidden in lite mode.
    expect(screen.queryByText(/Users & invitations/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Discovery monitor/i)).not.toBeInTheDocument();

    // Run now is present for scheduler_heartbeat, ABSENT for user_scheduled_discovery.
    const hbCard = document.querySelector('[data-job-id="scheduler_heartbeat"]') as HTMLElement;
    const userJobCard = document.querySelector('[data-job-id="user_scheduled_discovery"]') as HTMLElement;
    expect(within(hbCard).getByRole("button", { name: /Run now/i })).toBeInTheDocument();
    expect(within(userJobCard).queryByRole("button", { name: /Run now/i })).not.toBeInTheDocument();
    expect(within(userJobCard).getByText(/not scheduled/i)).toBeInTheDocument();

    // Neutral tones for idle / disabled / not_checked (no warning tone!).
    const pills = Array.from(document.querySelectorAll("[data-status-tone]"));
    expect(pills.length).toBeGreaterThan(0);
    for (const pill of pills) {
      expect(pill.getAttribute("data-status-tone")).toBe("neutral");
    }
  });

  it("hides Run discovery for a user with an own AI key and shows it for a public-only user", async () => {
    const user = userEvent.setup();
    const aiUserId = "00000000-0000-0000-0000-000000000011";
    const pubUserId = "00000000-0000-0000-0000-000000000012";

    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url: string) => {
        if (url.endsWith("/admin/operator/context")) {
          return jsonResp({
            mode: "multi_user",
            lite_mode: false,
            mail_configured: false,
            visible_sections: ["model_check", "jobs", "users", "pipeline", "discovery_monitor"],
          });
        }
        if (url.endsWith("/admin/operator/model-check")) {
          return jsonResp({
            provider: "local",
            model: "llama3.2",
            host: "localhost:11434",
            key_set: false,
            status: "ok",
            last_checked_at: "2026-12-03T07:00:00Z",
            last_check_ok: true,
            last_check_latency_ms: 42,
            last_check_reply: "OK",
            last_check_message: "The operator model responded normally.",
          });
        }
        if (url.endsWith("/admin/operator/jobs")) {
          return jsonResp({ items: [] });
        }
        if (url.endsWith("/admin/operator/users")) {
          return jsonResp({
            users: [
              {
                id: aiUserId,
                email: "byok@example.com",
                role: "user",
                state: "active",
                is_last_admin: false,
                last_seen_at: "2026-12-03T06:00:00Z",
                created_at: "2026-11-01T00:00:00Z",
                deactivated_at: null,
                pending_delete_at: null,
                delete_after_at: null,
                counts: { postings_found: 10, postings_scored: 8, postings_tracked: 2, discovery_runs: 3 },
                status_explanation: "Active account with normal sign-in access.",
              },
              {
                id: pubUserId,
                email: "public@example.com",
                role: "user",
                state: "active",
                is_last_admin: false,
                last_seen_at: "2026-12-03T06:00:00Z",
                created_at: "2026-11-01T00:00:00Z",
                deactivated_at: null,
                pending_delete_at: null,
                delete_after_at: null,
                counts: { postings_found: 5, postings_scored: 0, postings_tracked: 1, discovery_runs: 1 },
                status_explanation: "Active account with normal sign-in access.",
              },
            ],
            invites: [],
          });
        }
        if (url.endsWith(`/admin/operator/users/${aiUserId}/pipeline`)) {
          return jsonResp({
            user_id: aiUserId,
            email: "byok@example.com",
            state: "active",
            counts: { postings_found: 10, postings_scored: 8, postings_tracked: 2, discovery_runs: 3 },
            last_attempt: null,
            recent_errors: [],
            can_admin_run_discovery: false,
            admin_run_blocked_reason:
              "An administrator cannot start discovery for this user because they score postings on their own AI key; runs follow their own schedule.",
            status_explanation: "No discovery attempts have run for this user yet.",
          });
        }
        if (url.endsWith(`/admin/operator/users/${pubUserId}/pipeline`)) {
          return jsonResp({
            user_id: pubUserId,
            email: "public@example.com",
            state: "active",
            counts: { postings_found: 5, postings_scored: 0, postings_tracked: 1, discovery_runs: 1 },
            last_attempt: null,
            recent_errors: [],
            can_admin_run_discovery: true,
            admin_run_blocked_reason: null,
            status_explanation: "No discovery attempts have run for this user yet.",
          });
        }
        if (url.endsWith("/admin/operator/discovery/monitor")) {
          return jsonResp({
            paused: false,
            paused_at: null,
            pause_reason: null,
            active_count: 0,
            status_explanation: "Discovery is accepting new runs and the queue is currently empty.",
            queue: [],
            source_failures: [
              {
                source_name: "greenhouse",
                source_label: "Greenhouse",
                failure_count: 4,
                affected_users_count: 2,
                latest_error_category: "ConnectionError",
                latest_message: "Failed to read Greenhouse (ConnectionError).",
                last_failed_at: "2026-12-03T06:50:00Z",
              },
            ],
          });
        }
        return jsonResp({}, 404);
      }),
    );

    renderWithWorkspace(<OperatorPage />);

    expect(await screen.findByText("byok@example.com")).toBeInTheDocument();
    expect(screen.getByText(/Recent source failures across users/i)).toBeInTheDocument();
    expect(screen.getByText("Greenhouse")).toBeInTheDocument();

    // Inspect BYOK user -> Run discovery button is ABSENT and plain explanation shown.
    const pipelineButtons = screen.getAllByRole("button", { name: /^Pipeline$/i });
    await user.click(pipelineButtons[0]);
    expect(
      await screen.findByText(/cannot start discovery for this user because they score postings on their own AI key/i),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Run discovery for this user/i }),
    ).not.toBeInTheDocument();

    // Inspect public-only user -> Run discovery button IS shown.
    await user.click(pipelineButtons[1]);
    expect(
      await screen.findByRole("button", { name: /Run discovery for this user/i }),
    ).toBeInTheDocument();
  });

  it("shows plain-language operator visibility on Data & Privacy and admin-started runs on Discovery", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url: string) => {
        if (url.endsWith("/me/operator-visibility")) {
          return jsonResp({
            summary:
              "Your server operator can see only activity counts, account state, run statuses, sanitized errors, and timestamps.",
            visible_to_operator: ["Counts of postings found, scored, and tracked"],
            never_visible_to_operator: ["Your CV file or profile text"],
            admin_started_runs: [
              {
                attempt_id: "att-admin-1",
                queued_at: "2026-12-03T06:30:00Z",
                started_at: "2026-12-03T06:31:00Z",
                finished_at: "2026-12-03T06:32:00Z",
                phase: "completed",
              },
            ],
          });
        }
        if (url.includes("/discovery/attempts")) {
          return jsonResp({
            total: 1,
            limit: 10,
            offset: 0,
            has_more: false,
            items: [
              {
                id: "att-admin-1",
                user_id: "u1",
                user_email: "user@example.com",
                trigger_kind: "admin_collect",
                phase: "completed",
                outcome_reason: "Completed normally.",
                limit_hit: null,
                stop_requested_at: null,
                stop_requested_by: null,
                stop_actor_role: null,
                queued_at: "2026-12-03T06:30:00Z",
                started_at: "2026-12-03T06:31:00Z",
                finished_at: "2026-12-03T06:32:00Z",
                sources_checked: 2,
                postings_found: 6,
                postings_new: 4,
                limits: { max_duration_seconds: 300, max_network_requests: 100, max_model_tokens: 50000 },
                usage: { elapsed_seconds: 12, network_requests_used: 4, model_tokens_used: 0 },
              },
            ],
          });
        }
        return jsonResp({}, 404);
      }),
    );

    const { unmount } = renderWithWorkspace(<DataPrivacyPage />);
    expect(
      await screen.findByText(/What your server operator can see/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Discovery runs started by an administrator/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/Your CV file or profile text/i)).toBeInTheDocument();
    unmount();

    renderWithWorkspace(<DiscoveryPage />);
    await waitFor(() => {
      expect(screen.getByText(/Started by administrator/i)).toBeInTheDocument();
    });
  });

  it("reads ?invite=<token> on /welcome, accepts a valid invite, and surfaces withdrawn/expired errors", async () => {
    const user = userEvent.setup();
    window.history.pushState({}, "", "/welcome?invite=tok-valid-123");

    const fetchMock = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/auth/invite/tok-valid-123")) {
        return jsonResp({
          status: "pending",
          email: "invitee@example.com",
          expires_at: "2026-12-10T00:00:00Z",
        });
      }
      if (url.endsWith("/auth/invite/accept") && init?.method === "POST") {
        return jsonResp({
          status: "accepted",
          email: "invitee@example.com",
          sign_in_sent: true,
          message:
            "Invitation accepted for invitee@example.com. Check your inbox for your sign-in link.",
        });
      }
      if (url.endsWith("/auth/invite/tok-expired-999")) {
        return jsonResp({ detail: "This invitation has expired." }, 410);
      }
      return jsonResp({ sources: [] });
    });
    vi.stubGlobal("fetch", fetchMock);

    const { unmount } = renderWithWorkspace(<WelcomePage />);
    expect(await screen.findByText(/invitee@example\.com/i)).toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: /Accept invitation and send sign-in link/i }),
    );
    expect(
      await screen.findByText(/Invitation accepted for invitee@example\.com/i),
    ).toBeInTheDocument();
    unmount();

    window.history.pushState({}, "", "/welcome?invite=tok-expired-999");
    renderWithWorkspace(<WelcomePage />);
    expect(
      await screen.findByText(/This invitation has expired\./i),
    ).toBeInTheDocument();
    window.history.pushState({}, "", "/");
  });
});
