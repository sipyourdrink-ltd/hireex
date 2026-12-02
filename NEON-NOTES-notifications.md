# NEON-NOTES: Notifications (Part C1)

Branch: `neon/notifications`

## Design Overview (Clean-Room)

Implemented from `functional-list-notifications-20261202.md` (items 1–6) and `ui-rules-20261202.md`.

### Storage & Migration (`core/alerts/models.py`, migration `2026_12_02_0002`)

Migration `core/db/migrations/versions/2026_12_02_0002_user_alerts.py` (`down_revision = "2026_12_02_0001"`):
- `user_alert_preferences`: silence-by-default (`enabled = False`), independent topic flags (`topic_good_postings`, `topic_discovery_issue`, `topic_tracked_closed`), `email_frequency` (`never`, `daily`, `weekly`), `quiet_start_hour`, `quiet_end_hour`, `timezone`, and `last_email_summary_at`.
- `user_alert_entries`: newest-first paged in-app alerts with `kind`, optional `dedup_key` (for once-per-problem deduplication), `title`, `body`, `target_path`, `done_at`.
- `mail_delivery_attempts`: records the latest operator outgoing-mail attempt for health reporting.

### Outgoing Mail & Safety (`core/alerts/mailer.py`, `core/alerts/tokens.py`, `core/alerts/service.py`)

- **No default mail sender, reply address, host, or provider**: `OperatorMailConfig` defaults all fields to empty strings (`is_configured == False`). With nothing set by the operator, nothing is sent.
- **Silence by default**: when `enabled == False`, recording functions return `None` (nothing queued, nothing sent).
- **Calm wording**: plain sentences, zero exclamation marks, zero urgency words, zero grading, zero unread count badges anywhere in the UI.
- **Summaries**: `format_good_postings_summary` sorts by highest fit first, leads with top matches, and states how many more postings remain. Never sends one message per posting.
- **One-click stop link**: HMAC-SHA256 signed token (`core/alerts/tokens.py`) embedded in `List-Unsubscribe` header and email body pointing to `/notifications/stopped?token=...` -> `GET / POST /alerts/stop-email` (no sign-in required).

### API Endpoints (`api/routes/alerts.py`)

- `GET / PUT /alerts/preferences`
- `GET /alerts` (newest first, paged)
- `POST /alerts/{alert_id}/done`
- `POST /alerts/done-all`
- `GET / POST /alerts/stop-email?token=...` (public, no sign-in required)
- `GET /admin/alerts/mail-health` (operator-only)

### Web UI

- `/notifications` (`web/src/app/notifications/page.tsx`): master switch (off presented as a normal valid choice), 3 separate topic switches, frequency & quiet hours, newest-first paged list, Open link, Mark done, Mark all done with Undo. Navigation item has no unread count badge.
- `/notifications/stopped` (`web/src/app/notifications/stopped/page.tsx`): calm no-sign-in confirmation page for one-click email stop links.
- `/operator` (`web/src/app/operator/page.tsx`): Outgoing Mail Health card (one sentence, timestamp, logs hint).

## Spec Item to Test Mapping

| Spec item | Backend test (`tests/unit/test_alerts.py`) | Web test (`web/tests/unit/notifications.test.tsx` & `web/tests/e2e/smoke-and-a11y.spec.ts`) |
|---|---|---|
| 1. Choose whether to hear anything (off by default, off queues/sends nothing) | `test_item1_off_by_default_queues_nothing_and_sends_nothing` | `Items 1-3: Off by default as a normal choice...` |
| 2. Choose topics separately (one summary for postings, once per discovery problem, tracked closed) | `test_item2_topics_independent_summary_and_dedup_and_calm_tone` | `Items 1-3: Off by default as a normal choice...` |
| 3. How & how often (in-app, optional operator mail, daily/weekly/never, quiet hours, <=1/period, no default provider) | `test_item3_email_respects_no_default_config_quiet_hours_and_period_cap` | `Items 1-3: Off by default as a normal choice...` |
| 4. Read & clear (newest-first paged list, opens target, mark one done, mark all done, no unread badge) | `test_item4_in_app_list_paging_and_mark_done_actions` | `Item 4: In-app list newest first with paging...` + axe a11y on `/notifications` |
| 5. Stop email in one step without signing in | `test_item5_one_click_stop_email_works_without_signin` | `Item 5: One-click stop page confirms calmly...` + axe a11y on `/notifications/stopped` |
| 6. Operator outgoing-mail health (one sentence + timestamp + logs) | `test_item6_operator_mail_health` | `Item 6: Operator page displays outgoing mail health...` + axe a11y on `/operator` |
| Migration chaining | `test_alerts_migration_chains_from_discovery_migration` | — |
