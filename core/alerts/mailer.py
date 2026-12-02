"""Operator-configured outgoing SMTP mail sender.

Ships NO default sender address, reply address, mail host, or mail provider.
When the operator leaves host or sender blank, nothing is sent.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage
import os
import smtplib


@dataclass(frozen=True, slots=True)
class OperatorMailConfig:
    """Operator-supplied outgoing SMTP configuration (all empty by default)."""

    host: str = ""
    port: int = 587
    from_address: str = ""
    reply_to: str = ""
    username: str = ""
    password: str = ""
    use_tls: bool = True

    @property
    def is_configured(self) -> bool:
        """True only when the operator explicitly configured both host and sender."""
        return bool(self.host.strip() and self.from_address.strip())

    @classmethod
    def from_env(cls) -> OperatorMailConfig:
        """Load configuration from environment variables with empty defaults."""
        raw_port = (os.environ.get("HIREEX_MAIL_PORT") or "").strip()
        try:
            port = int(raw_port) if raw_port else 587
        except ValueError:
            port = 587
        raw_tls = (os.environ.get("HIREEX_MAIL_USE_TLS") or "true").strip().lower()
        return cls(
            host=(os.environ.get("HIREEX_MAIL_HOST") or "").strip(),
            port=port,
            from_address=(os.environ.get("HIREEX_MAIL_FROM") or "").strip(),
            reply_to=(os.environ.get("HIREEX_MAIL_REPLY_TO") or "").strip(),
            username=(os.environ.get("HIREEX_MAIL_USER") or "").strip(),
            password=(os.environ.get("HIREEX_MAIL_PASS") or "").strip(),
            use_tls=raw_tls not in {"0", "false", "no", "off"},
        )


@dataclass(frozen=True, slots=True)
class MailSendResult:
    """Outcome of a single outgoing-mail attempt."""

    sent: bool
    configured: bool
    reason: str


MailTransport = Callable[[OperatorMailConfig, EmailMessage], None]


def _smtp_send(config: OperatorMailConfig, msg: EmailMessage) -> None:
    """Blocking SMTP delivery using stdlib ``smtplib`` (operator host only)."""
    with smtplib.SMTP(config.host, config.port, timeout=15) as client:
        if config.use_tls:
            client.starttls()
        if config.username:
            client.login(config.username, config.password)
        client.send_message(msg)


async def send_operator_mail(
    config: OperatorMailConfig,
    *,
    to_address: str,
    subject: str,
    body_text: str,
    stop_link: str,
    transport: MailTransport | None = None,
) -> MailSendResult:
    """Send a plain-text summary email if and only if operator mail is configured."""
    if not config.is_configured:
        return MailSendResult(
            sent=False,
            configured=False,
            reason="Outgoing mail is not configured by the operator.",
        )

    msg = EmailMessage()
    msg["From"] = config.from_address
    msg["To"] = to_address
    if config.reply_to:
        msg["Reply-To"] = config.reply_to
    msg["Subject"] = subject
    msg["List-Unsubscribe"] = f"<{stop_link}>"
    msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.set_content(body_text)

    sender = transport or _smtp_send
    try:
        await asyncio.to_thread(sender, config, msg)
    except Exception as exc:
        return MailSendResult(
            sent=False,
            configured=True,
            reason=f"Mail delivery failed ({type(exc).__name__}).",
        )
    return MailSendResult(
        sent=True,
        configured=True,
        reason="Outgoing mail delivered normally.",
    )
