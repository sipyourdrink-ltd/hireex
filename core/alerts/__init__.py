"""Clean-room user alerts and optional operator-configured mail summaries."""

from __future__ import annotations

from core.alerts.mailer import MailSendResult, OperatorMailConfig, send_operator_mail
from core.alerts.models import (
    AlertEntry,
    AlertKind,
    AlertPreferences,
    EmailFrequency,
    MailDeliveryAttempt,
)
from core.alerts.tokens import mint_stop_email_token, verify_stop_email_token

__all__ = [
    "AlertEntry",
    "AlertKind",
    "AlertPreferences",
    "EmailFrequency",
    "MailDeliveryAttempt",
    "MailSendResult",
    "OperatorMailConfig",
    "mint_stop_email_token",
    "send_operator_mail",
    "verify_stop_email_token",
]
