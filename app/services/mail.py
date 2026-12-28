"""Production SMTP transport for Hireex.

This module is the only place ``smtplib`` is used. It sends through a
configured SMTP relay over either implicit TLS (``smtps://``, port 465)
or STARTTLS (``smtp://``, port 587) — never plaintext credentials, never
a provider API. The higher-level callables keep the two call shapes this
codebase already expects:

* :meth:`SmtpMailer.__call__` — ``await mailer(to=..., subject=..., body=...)``
  for the auth magic-link and admin invitation routes (``app.state.mailer``).
* :meth:`SmtpMailer.as_email_sender` — an ``EmailSender`` returning ``bool``
  for the opt-in notifications service (``app.state.notification_email_sender``).

Behavioural contract:

* Disabled when no SMTP URL is configured: :func:`create_mailer` returns
  ``None`` and callers fall back to their explicit "not configured" state,
  so local development needs no mail setup and never breaks.
* Credentials (username/password parsed from the URL) never appear in
  ``repr``, log lines, or error messages. Errors are wrapped in
  :class:`MailTransportError` / :class:`MailDeliveryError` with generic,
  actionable copy that names the failure class, not the server reply.
* Recipient and subject are validated before any socket opens, and header
  values are set through :class:`email.message.EmailMessage`, which
  rejects CR/LF injection. A fixed set of templates is built here; callers
  pass only plain text subject/body, never raw headers.
* The blocking ``smtplib`` call runs in ``asyncio.to_thread`` with a
  bounded timeout, so a slow relay cannot stall the event loop.

Tests replace ``smtplib.SMTP`` / ``smtplib.SMTP_SSL`` with fakes; nothing
in this module opens a network connection itself.
"""

from __future__ import annotations

import asyncio
import logging
import re
import smtplib
import socket
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import TYPE_CHECKING, Literal
from urllib.parse import unquote, urlsplit

from app.config import Settings

if TYPE_CHECKING:  # pragma: no cover - typing only
    from app.services.notifications import EmailSender, OutgoingEmail

logger = logging.getLogger("hireex.mail")

SmtpMode = Literal["smtps", "smtp_starttls"]

DEFAULT_SMTP_TIMEOUT_SECONDS = 10.0
MAX_SMTP_TIMEOUT_SECONDS = 60.0
MIN_SMTP_TIMEOUT_SECONDS = 0.1

_DEFAULT_PORTS: dict[str, int] = {"smtps": 465, "smtp": 587}

_HOSTNAME_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")

# One address, no display name, no angle-bracket smuggling.
_ADDRESS_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")


class MailError(Exception):
    """Base for mail failures; messages are always safe to surface/log."""


class MailDeliveryError(MailError):
    """Refused before sending: bad recipient/subject/body, not configured."""


class MailTransportError(MailError):
    """The relay rejected or dropped the message; safe generic copy."""


def validate_email_address(value: object, *, what: str = "email") -> str:
    """Return ``value`` if it is exactly a bare mailbox address, else raise."""
    if not isinstance(value, str):
        raise MailDeliveryError(f"invalid {what}: address must be a string")
    if value != value.strip():
        raise MailDeliveryError(f"invalid {what}: not a valid email address")
    address = value
    if not address or len(address) > 320 or "\r" in address or "\n" in address:
        raise MailDeliveryError(f"invalid {what}: not a valid email address")
    if any(ch.isspace() for ch in address):
        raise MailDeliveryError(f"invalid {what}: not a valid email address")
    if address.count("@") != 1 or not _ADDRESS_RE.fullmatch(address):
        raise MailDeliveryError(f"invalid {what}: not a valid email address")
    return address


@dataclass(frozen=True, slots=True)
class SmtpSettings:
    """Validated SMTP relay endpoint. Credentials stay out of ``repr``."""

    host: str
    port: int
    mode: SmtpMode
    username: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)
    timeout: float = DEFAULT_SMTP_TIMEOUT_SECONDS

    def __post_init__(self) -> None:
        if not self.host or any(ch.isspace() for ch in self.host):
            raise ValueError("smtp host must be a bare hostname without whitespace")
        if not (1 <= self.port <= 65535):
            raise ValueError("smtp port must be between 1 and 65535")
        if self.mode not in ("smtps", "smtp_starttls"):
            raise ValueError("smtp mode must be smtps or smtp_starttls")
        if not (MIN_SMTP_TIMEOUT_SECONDS <= self.timeout <= MAX_SMTP_TIMEOUT_SECONDS):
            raise ValueError("smtp timeout must be between 0.1 and 60 seconds")
        if (self.username is None) != (self.password is None):
            raise ValueError("smtp username and password must both be set or both absent")
        if self.username is not None and not self.username.strip():
            raise ValueError("smtp username must not be blank")


def parse_smtp_url(url: str, *, timeout: float = DEFAULT_SMTP_TIMEOUT_SECONDS) -> SmtpSettings:
    """Parse ``smtps://user:pass@host:port`` / ``smtp://host:port`` without echoing it."""
    raw = url.strip()
    if not raw or any(ch.isspace() for ch in raw):
        raise ValueError("HIREEX_SMTP_URL must not be empty or contain whitespace")
    try:
        parts = urlsplit(raw)
    except ValueError:
        raise ValueError("HIREEX_SMTP_URL must be an smtp:// or smtps:// URL") from None
    if parts.scheme not in ("smtp", "smtps"):
        raise ValueError("HIREEX_SMTP_URL must use the smtp:// or smtps:// scheme")
    if not parts.hostname:
        raise ValueError("HIREEX_SMTP_URL must include a host")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("HIREEX_SMTP_URL must not include a path, query, or fragment")
    try:
        port = parts.port
    except ValueError:
        raise ValueError("HIREEX_SMTP_URL has an invalid port") from None
    if port is None:
        port = _DEFAULT_PORTS[parts.scheme]
    if not (1 <= port <= 65535):
        raise ValueError("HIREEX_SMTP_URL has an invalid port")
    hostname = parts.hostname
    if any(ch.isspace() for ch in hostname) or not hostname:
        raise ValueError("HIREEX_SMTP_URL must include a host")
    if hostname != hostname.encode("ascii", "ignore").decode("ascii"):
        raise ValueError("HIREEX_SMTP_URL must include a host")
    if len(hostname) > 253 or not all(
        _HOSTNAME_LABEL.fullmatch(label) for label in hostname.split(".")
    ):
        raise ValueError("HIREEX_SMTP_URL must include a host")
    if parts.username is None and parts.password is not None:
        raise ValueError("HIREEX_SMTP_URL has malformed credentials")
    username = unquote(parts.username) if parts.username else None
    password = unquote(parts.password) if parts.password else None
    if username is not None and not username.strip():
        raise ValueError("HIREEX_SMTP_URL has malformed credentials")
    mode: SmtpMode = "smtps" if parts.scheme == "smtps" else "smtp_starttls"
    return SmtpSettings(
        host=hostname,
        port=port,
        mode=mode,
        username=username,
        password=password,
        timeout=timeout,
    )


def smtp_settings_from_settings(settings: Settings) -> SmtpSettings | None:
    """Build SMTP settings from validated app settings, or ``None`` when unset."""
    url = getattr(settings, "smtp_url", None)
    if url is None:
        return None
    timeout = getattr(settings, "smtp_timeout_seconds", DEFAULT_SMTP_TIMEOUT_SECONDS)
    return parse_smtp_url(url, timeout=timeout)


def _safe_error(operation: str, error: BaseException) -> str:
    """Generic, actionable copy for one SMTP operation. Never echoes the reply."""
    detail = type(error).__name__
    if isinstance(error, (socket.timeout, TimeoutError)):
        reason = "the mail server did not answer in time"
    elif isinstance(error, smtplib.SMTPAuthenticationError):
        reason = "the mail server refused the credentials"
    elif isinstance(error, (smtplib.SMTPConnectError, smtplib.SMTPHeloError)):
        reason = "the mail server could not be reached"
    elif isinstance(
        error,
        (
            smtplib.SMTPRecipientsRefused,
            smtplib.SMTPSenderRefused,
            smtplib.SMTPDataError,
        ),
    ):
        reason = "the mail server refused the message"
    elif isinstance(error, smtplib.SMTPException):
        reason = "the mail server reported an error"
    elif isinstance(error, (ConnectionRefusedError, socket.gaierror, OSError)):
        reason = "the mail server could not be reached"
    else:
        reason = "an unexpected mail transport error occurred"
    logger.warning("mail delivery failed during %s: %s", operation, detail)
    return f"email delivery failed: {reason}; check HIREEX_SMTP_URL and try again"


def _build_message(*, sender: str, recipient: str, subject: str, body: str) -> EmailMessage:
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject  # policy rejects CR/LF - injection impossible
    message.set_content(body)
    return message


def _send_sync(
    settings: SmtpSettings,
    *,
    sender: str,
    recipient: str,
    subject: str,
    body: str,
) -> None:
    message = _build_message(sender=sender, recipient=recipient, subject=subject, body=body)
    timeout = settings.timeout
    if settings.mode == "smtps":
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(
            settings.host, settings.port, timeout=timeout, context=context
        ) as client:
            if settings.username is not None:
                client.login(settings.username, settings.password or "")
            client.send_message(message)
    else:
        with smtplib.SMTP(settings.host, settings.port, timeout=timeout) as client:
            client.ehlo()
            client.starttls(context=ssl.create_default_context())
            client.ehlo()
            if settings.username is not None:
                client.login(settings.username, settings.password or "")
            client.send_message(message)


class SmtpMailer:
    """Async SMTP sender. Callable both ways the codebase already expects."""

    def __init__(
        self,
        settings: SmtpSettings,
        *,
        from_address: str,
        timeout: float | None = None,
    ) -> None:
        self._settings = settings
        self._from = validate_email_address(from_address, what="from address")
        if timeout is not None:
            # Re-validate through the frozen dataclass so 0/inf cannot slip in.
            object.__setattr__(
                self._settings,
                "timeout",
                SmtpSettings(
                    host=settings.host,
                    port=settings.port,
                    mode=settings.mode,
                    username=settings.username,
                    password=settings.password,
                    timeout=timeout,
                ).timeout,
            )
        self._logs: list[str] = []

    @property
    def configured(self) -> bool:
        return True

    async def __call__(
        self, to: str, *, subject: str, body: str
    ) -> bool:
        recipient = validate_email_address(to, what="recipient address")
        if not isinstance(subject, str) or not subject.strip():
            raise MailDeliveryError("invalid subject: a subject is required")
        if "\r" in subject or "\n" in subject:
            raise MailDeliveryError("invalid subject: must not contain line breaks")
        if not isinstance(body, str) or not body.strip():
            raise MailDeliveryError("invalid body: a message body is required")
        try:
            await asyncio.to_thread(
                _send_sync,
                self._settings,
                sender=self._from,
                recipient=recipient,
                subject=subject.strip(),
                body=body,
            )
        except (MailDeliveryError, MailTransportError):
            raise
        except Exception as error:  # smtplib, socket, ssl, OSError - all wrapped
            raise MailTransportError(_safe_error("send", error)) from None
        # No address in logs: they outlive account deletion.
        logger.info("mail sent")
        self._logs.append("sent")
        return True

    def as_email_sender(self) -> EmailSender:
        """Adapt to the notifications ``EmailSender`` (``bool``, never raises)."""

        async def sender(message: OutgoingEmail) -> bool:
            try:
                await self(
                    message.recipient, subject=message.subject, body=message.body
                )
            except MailError:
                return False
            return True

        return sender


def create_mailer(settings: Settings) -> SmtpMailer | None:
    """Return the production mailer, or ``None`` when SMTP is unconfigured.

    ``None`` is the explicit disabled state: callers keep their "not
    configured" behaviour (503 for magic links, ``unavailable`` for
    opt-in email) and local development works with no mail setup at all.
    """
    smtp = smtp_settings_from_settings(settings)
    if smtp is None:
        return None
    from_address = getattr(settings, "smtp_from", None)
    if not from_address:
        return None
    return SmtpMailer(smtp, from_address=from_address)


__all__ = [
    "DEFAULT_SMTP_TIMEOUT_SECONDS",
    "MAX_SMTP_TIMEOUT_SECONDS",
    "MailDeliveryError",
    "MailError",
    "MailTransportError",
    "SmtpMailer",
    "SmtpMode",
    "SmtpSettings",
    "create_mailer",
    "parse_smtp_url",
    "smtp_settings_from_settings",
    "validate_email_address",
]
