"""Admin-console primitives (MT-19).

Public surface re-exported from this package:

* :func:`is_ultra_admin_email` — case-insensitive allowlist match against
  ``Settings.admin.ultra_admins``. The ground truth for ultra-admin
  promotion is the env, NOT a DB row (per the ticket's risk note on
  "ultra-admin allowlist drift").
* :func:`get_mode` / :func:`set_mode` — read/write
  ``app_settings.mode`` (preflight | live). Read order is env →
  ``app_settings`` row → :class:`AdminSettings` default.
* :class:`InvitationService` — pending → approved transitions and bulk
  send orchestration.
* :func:`write_audit` — append-only ``admin_audit`` row helper.

Routes consume these via :mod:`api.routes.admin.*`; the modules here
are deliberately framework-agnostic so the same logic can be reused
from CLI / RQ jobs / future cron sweepers.
"""

from __future__ import annotations

from core.admin.audit import (
    audit_email_send,
    merge_impersonation_payload,
    write_audit,
)
from core.admin.email_client import (
    GotrueSendResult,
    ResendError,
    ResendHealth,
    build_admin_gotrue_payload,
    render_branded_email,
    send_admin_gotrue_magic_link,
    send_email,
    verify_resend_account,
)
from core.admin.invitations import (
    InvitationError,
    InvitationService,
    is_email_approved,
    upsert_pending,
    upsert_pending_returning_id,
)
from core.admin.mode import AppMode, get_mode, set_mode
from core.admin.ultra_admin import is_ultra_admin_email

__all__ = [
    "AppMode",
    "GotrueSendResult",
    "InvitationError",
    "InvitationService",
    "ResendError",
    "ResendHealth",
    "audit_email_send",
    "build_admin_gotrue_payload",
    "get_mode",
    "is_email_approved",
    "is_ultra_admin_email",
    "merge_impersonation_payload",
    "render_branded_email",
    "send_admin_gotrue_magic_link",
    "send_email",
    "set_mode",
    "upsert_pending",
    "upsert_pending_returning_id",
    "verify_resend_account",
    "write_audit",
]

# MT-40: plan override module is wired through core.billing.plans directly;
# no re-export needed here since routes import from core.billing.plans.
