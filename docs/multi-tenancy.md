# Shared postings and private user data

[Русский](ru/multi-tenancy.md) · [Lite mode](lite-mode.md) · [Database roles](database-roles.md)

**A posting can appear in two accounts. Each account has its own actions,
notes and scores.** Only import postings suitable for everyone on this
installation, including when you supply a CSV.

## Who is signed in

- **Local Lite** resolves requests to one owner without a login. Keep the
  port on loopback. Two browsers using this installation see the same account.
- **Authenticated mode** uses revocable sessions in `user_sessions` and
  checks a CSRF token for authenticated writes. Remote access requires
  `HIREEX_LOCAL_SINGLE_USER=false`, `HIREEX_ALLOW_REMOTE=true`, a host
  allowlist, a data directory and a signing secret. See
  [configuration](../app/config.py) and [identity](../app/auth.py).
- [Admin routes](../app/routes/admin.py) allow authorized account, session
  and run management. There is no impersonation route.

## What each account sees

| Scope | Data |
|---|---|
| Installation | [Canonical postings](../app/tables/jobs.py) in `job_postings`, duplicate links and the [shared refresh deadline](../migrations/versions/0016_source_sync.py) in `source_sync_state`. |
| Account | Profile, [source switches and board lists](../app/settings_store.py), company blocks, discovery history, notifications and posting observations. |
| Account and posting | Actions, archive state and notes in `user_job_states`, history in `user_job_events` and scores in `job_scores`. |
| Private application files | Per-user settings mirror, onboarding draft, feedback and [model configuration](../domain/llm.py), including any model credentials. |

[Job queries](../domain/job_query.py) join each posting to the caller's state
and score. If you save a job, another member can still see it as open.
Switching off a [source](ingestion.md) changes future collection for your
account. It does not remove the shared postings.

## Export, deletion and retention

`GET /api/privacy/export` returns your data with model credentials omitted.
Some sections have row limits. With typed confirmation,
`DELETE /api/privacy/account` removes your private files, then erases your
account in one database transaction: your records, sessions, sign-in links,
invitations and email address. `retained` in the
[result](../app/services/privacy.py) names what stays and why. The installation
owner keeps a record without an address. Shared postings stay. Backups are
separate.

Row-level security is forced, so it also applies to the role that owns the
schema, which in Lite is not a superuser. Policies named `*_erasure_owner` let
only that role reach other rows, and only while an erasure or purge function
runs. The application role gains no access from them.

[Maintenance](../app/services/maintenance.py) runs by itself, in local mode
too, at start and every 15 minutes. It removes expired sign-in links, ended
sessions and invitations, administration and run log entries, and notifications
read or dismissed, once they are 29 days old (sign-in links as soon as they
expire), onboarding drafts older than 24 hours and feedback beyond the last 500
entries. Review the reported errors and retained
records. See the [privacy policy](legal/privacy.md) for data sent to configured
services and [release checks](release-plan.md#r6--production) for verification
with two accounts.
