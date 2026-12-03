import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

const MOCK_API_BASE = "http://127.0.0.1:3199";

async function mockHireexApi(page: import("@playwright/test").Page) {
  await page.route(`${MOCK_API_BASE}/**`, async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const method = route.request().method();

    if (path === "/healthz") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ status: "ok" }),
      });
    }
    if (path === "/jobs" && method === "GET") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          total: 2,
          items: [
            {
              id: 2001,
              role_title: "Backend Python Engineer",
              company_title: "Kestrel Labs",
              role_location: "Remote (Europe)",
              work_type: "remote",
              salary: "EUR 110,000",
              url: "https://remoteok.example.com/remote-jobs/kestrel-2001",
              source: "remoteok",
              posting_date: "2026-12-02T12:00:00Z",
              collection_date: "2026-12-02T18:00:00Z",
              role_description:
                "Own FastAPI services and PostgreSQL workers in a calm remote team.",
              final_score: 90,
              final_score_adjusted: 94,
              role_fit: 9.2,
              stack_match: 9.4,
              salary_potential: 8.8,
              growth: 8.5,
              reasoning_summary: "Strong Python, FastAPI, and remote Europe fit.",
              match_evidence: {
                matched: ["Python + FastAPI", "PostgreSQL"],
                missing: [],
                bonus: ["Remote Europe"],
              },
              user_action: "next",
              user_action_ts: "2026-12-02T18:30:00Z",
              user_action_reason: "Check engineering handbook.",
              is_archived: false,
            },
            {
              id: 2002,
              role_title: "Linden Forge raises $14M for local-first developer tools",
              company_title: "Linden Forge",
              role_location: "Berlin",
              work_type: "hybrid",
              salary: null,
              url: "https://techcrunch.example.com/2026/12/01/linden-forge",
              source: "techcrunch",
              posting_date: "2026-12-01T10:00:00Z",
              collection_date: "2026-12-02T17:00:00Z",
              role_description:
                "Linden Forge announced a $14M round to grow its local-first developer tools team.",
              final_score: 76,
              final_score_adjusted: 79,
              role_fit: 8.0,
              stack_match: 7.5,
              salary_potential: 7.5,
              growth: 8.2,
              reasoning_summary: "Funding signal in your preferred domain.",
              match_evidence: { matched: ["Developer tools"], missing: [] },
              user_action: "rejected",
              user_action_ts: "2026-12-02T17:15:00Z",
              user_action_reason: null,
              is_archived: false,
            },
          ],
        }),
      });
    }
    if (path.startsWith("/jobs/") && method === "POST") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ ok: true, accepted: 1 }),
      });
    }
    if (path === "/discovery/status") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          is_working: false,
          working_since: null,
          current_attempt: null,
          last_finished_at: "2026-12-02T18:10:00Z",
          last_outcome: "completed",
          last_outcome_reason: "Completed normally after checking 2 source(s).",
          last_limit_hit: null,
          last_attempt_id: "00000000-0000-4000-8000-000000000001",
          schedule: {
            enabled: false,
            cadence_minutes: 360,
            max_duration_seconds: 300,
            max_network_requests: 100,
            max_model_tokens: 50000,
            next_due_at: null,
            updated_at: "2026-12-02T18:00:00Z",
          },
        }),
      });
    }
    if (path === "/discovery/attempts" || path === "/admin/discovery/attempts") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          total: 1,
          limit: 10,
          offset: 0,
          has_more: false,
          items: [
            {
              id: "00000000-0000-4000-8000-000000000001",
              user_id: "00000000-0000-4000-8000-000000000099",
              user_email: "seeker@example.com",
              trigger_kind: "manual",
              phase: "completed",
              outcome_reason: "Completed normally after checking 2 source(s).",
              limit_hit: null,
              stop_requested_at: null,
              stop_requested_by: null,
              stop_actor_role: null,
              queued_at: "2026-12-02T18:09:40Z",
              started_at: "2026-12-02T18:09:42Z",
              finished_at: "2026-12-02T18:10:00Z",
              sources_checked: 2,
              postings_found: 12,
              postings_new: 4,
              limits: {
                max_duration_seconds: 300,
                max_network_requests: 100,
                max_model_tokens: 50000,
              },
              usage: {
                elapsed_seconds: 18,
                network_requests_used: 2,
                model_tokens_used: 0,
              },
            },
          ],
        }),
      });
    }
    if (path.endsWith("/events")) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          attempt_id: "00000000-0000-4000-8000-000000000001",
          items: [
            {
              seq: 1,
              occurred_at: "2026-12-02T18:09:42Z",
              severity: "info",
              message: "Discovery attempt started.",
            },
          ],
        }),
      });
    }
    if (path === "/admin/discovery/overview") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          healthy: true,
          summary: "Background discovery is healthy.",
          active_attempts: 0,
          last_completed_at: "2026-12-02T18:10:00Z",
          last_failure_at: null,
          last_failure_reason: null,
          logs_hint: "docker compose logs api-worker",
        }),
      });
    }
    if (path === "/admin/invitations") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          items: [
            {
              id: "inv-1",
              email: "member@example.com",
              status: "pending",
              created_at: "2026-12-02T12:00:00Z",
            },
          ],
        }),
      });
    }
    if (path === "/alerts/preferences") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          enabled: false,
          topic_good_postings: true,
          topic_discovery_issue: true,
          topic_tracked_closed: true,
          email_frequency: "never",
          quiet_start_hour: 22,
          quiet_end_hour: 8,
          timezone: "UTC",
          mail_configured_by_operator: false,
          updated_at: "2026-12-02T18:00:00Z",
        }),
      });
    }
    if (path === "/alerts") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          total: 1,
          limit: 10,
          offset: 0,
          has_more: false,
          items: [
            {
              id: "alert-1",
              kind: "good_postings_summary",
              title: "New postings that fit your profile",
              body: "Top matches: Backend Python Engineer at Kestrel Labs.",
              target_path: "/",
              done_at: null,
              created_at: "2026-12-02T18:15:00Z",
            },
          ],
        }),
      });
    }
    if (path === "/admin/alerts/mail-health") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          configured: false,
          working: false,
          summary: "Outgoing mail is not configured, so no emails are being sent.",
          last_attempt_at: null,
          logs_hint: "docker compose logs api api-worker",
        }),
      });
    }
    if (path === "/admin/operator/context") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          mode: "multi_user",
          lite_mode: false,
          mail_configured: false,
          visible_sections: [
            "model_check",
            "jobs",
            "users",
            "pipeline",
            "discovery_monitor",
          ],
        }),
      });
    }
    if (path === "/admin/operator/model-check") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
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
        }),
      });
    }
    if (path === "/admin/operator/jobs") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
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
              status_explanation: "This job completed normally on its last run.",
              last_run_at: "2026-12-03T06:55:00Z",
              last_result: "ok",
              last_duration_ms: 15,
              next_run_at: "2026-12-03T06:56:00Z",
              next_run_label: "2026-12-03T06:56:00Z",
              recent_runs: [],
            },
          ],
        }),
      });
    }
    if (path === "/admin/operator/users") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          users: [
            {
              id: "00000000-0000-0000-0000-000000000001",
              email: "operator@example.com",
              role: "admin",
              state: "active",
              is_last_admin: true,
              last_seen_at: "2026-12-03T06:50:00Z",
              created_at: "2026-11-01T09:00:00Z",
              deactivated_at: null,
              pending_delete_at: null,
              delete_after_at: null,
              counts: {
                postings_found: 12,
                postings_scored: 6,
                postings_tracked: 2,
                discovery_runs: 3,
              },
              status_explanation: "Active account with normal sign-in access.",
            },
          ],
          invites: [],
        }),
      });
    }
    if (path === "/admin/operator/discovery/monitor") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          paused: false,
          paused_at: null,
          pause_reason: null,
          active_count: 0,
          status_explanation:
            "Discovery is accepting new runs and the queue is currently empty.",
          queue: [],
          source_failures: [],
        }),
      });
    }
    if (path === "/me/operator-visibility") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          summary:
            "Your server operator can see only activity counts, account state, run statuses, sanitized errors, and timestamps.",
          visible_to_operator: ["Activity counts and account state"],
          never_visible_to_operator: ["Your CV, notes, scores, and API keys"],
          admin_started_runs: [],
        }),
      });
    }
    return route.fulfill({ status: 404, body: "{}" });
  });
}

const ROUTES = [
  { path: "/", heading: "Postings" },
  { path: "/welcome", heading: "Welcome to Hireex" },
  { path: "/profile", heading: "Profile" },
  { path: "/sources", heading: "Sources & AI" },
  { path: "/applications", heading: "Applications" },
  { path: "/discovery", heading: "Discovery" },
  { path: "/notifications", heading: "Notifications" },
  { path: "/notifications/stopped", heading: "Email summaries stopped" },
  { path: "/data", heading: "Data & Privacy" },
  { path: "/status", heading: "Hireex is running" },
  { path: "/operator", heading: "Operator console" },
];

for (const { path, heading } of ROUTES) {
  test(`smoke + axe WCAG 2 AA accessibility on ${path}`, async ({ page }) => {
    await mockHireexApi(page);
    await page.goto(path);
    await expect(
      page.getByRole("heading", { level: 1, name: heading }),
    ).toBeVisible();

    const lightScan = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    expect(lightScan.violations).toEqual([]);

    // Also verify dark theme contrast & accessibility.
    await page
      .getByRole("button", { name: /Switch to dark theme/i })
      .click();
    await page.waitForFunction(() =>
      document.documentElement.classList.contains("dark"),
    );
    await page.waitForTimeout(200);
    const darkScan = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    expect(darkScan.violations).toEqual([]);
  });
}
