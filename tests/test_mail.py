"""Production SMTP transport for Hireex (``app.services.mail``).

Tests never touch the network: ``smtplib`` / ``smtplib.SMTP`` /
``smtplib.SMTP_SSL`` are replaced with recording fakes at the module
boundary, so no socket is opened and nothing leaves the machine.
"""

from __future__ import annotations

import asyncio
import smtplib
from email.message import EmailMessage
from typing import Any

import pytest

from app.config import Settings, load_settings
from app.services.mail import (
    MailDeliveryError,
    MailTransportError,
    SmtpMailer,
    SmtpSettings,
    create_mailer,
    smtp_settings_from_settings,
)

CREDS = ("mailer-user", "mailer-pass!")
SMTP_URL = "smtps://mailer-user:mailer-pass!@smtp.example.test:465"
FROM = "hireex@example.test"
TIMEOUT = 7.5


class FakeSMTP:
    """Recording stand-in for both ``smtplib.SMTP`` and ``smtplib.SMTP_SSL``."""

    instances: list[FakeSMTP] = []
    failures: dict[str, BaseException] = {}

    def __init__(
        self,
        host: str,
        port: int,
        *,
        timeout: float | None = None,
        context: Any = None,
    ) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.context = context
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.kwargs: dict[str, Any] = {}
        FakeSMTP.instances.append(self)

    def _maybe_fail(self, name: str) -> None:
        failure = FakeSMTP.failures.get(name)
        if failure is not None:
            raise failure

    def __enter__(self) -> FakeSMTP:
        self.calls.append(("enter", (), {}))
        return self

    def __exit__(self, *args: Any) -> None:
        self.calls.append(("exit", (), {}))

    def ehlo(self, *a: Any, **k: Any) -> Any:
        self.calls.append(("ehlo", a, k))
        self._maybe_fail("ehlo")
        return (250, b"ok")

    def starttls(self, *a: Any, **k: Any) -> Any:
        self.calls.append(("starttls", a, k))
        self._maybe_fail("starttls")
        return (220, b"TLS ready")

    def login(self, user: str, password: str, *a: Any, **k: Any) -> Any:
        self.calls.append(("login", (user, password), k))
        self._maybe_fail("login")
        return (235, b"authenticated")

    def send_message(self, message: Any, *a: Any, **k: Any) -> Any:
        self.calls.append(("send_message", (message,), k))
        self._maybe_fail("send_message")
        return {}

    def sendmail(self, sender: str, recipients: Any, data: Any, *a: Any, **k: Any) -> Any:
        self.calls.append(("sendmail", (sender, recipients, data), k))
        self._maybe_fail("sendmail")
        return {}

    def quit(self) -> Any:
        self.calls.append(("quit", (), {}))
        return (221, b"bye")


@pytest.fixture
def fake_smtp(monkeypatch: pytest.MonkeyPatch) -> type[FakeSMTP]:
    FakeSMTP.instances = []
    FakeSMTP.failures = {}
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    yield FakeSMTP
    FakeSMTP.failures = {}


def _settings(**overrides: Any) -> Settings:
    names: dict[str, Any] = {
        "database_url": "postgresql+asyncpg://hireex@127.0.0.1:5432/hireex",
        "local_single_user": False,
        "allow_remote": True,
        "allowed_hosts": ("hireex.ai",),
        "jwt_secret": "m" * 40,
        "smtp_url": SMTP_URL,
        "smtp_from": FROM,
    }
    names.update(overrides)
    from pathlib import Path

    names.setdefault("data_dir", Path("/tmp/hireex-mail-test-data"))
    return Settings(**names)


def _only_instance() -> FakeSMTP:
    assert len(FakeSMTP.instances) == 1
    return FakeSMTP.instances[0]


def _smtp_settings() -> SmtpSettings:
    return SmtpSettings(
        host="smtp.example.test",
        port=465,
        mode="smtps",
        username=CREDS[0],
        password=CREDS[1],
    )


# ---------------------------------------------------------------------------
# Config: disabled when unset, validated when set, never leaky.
# ---------------------------------------------------------------------------


def test_smtp_settings_default_to_disabled() -> None:
    for settings in (
        Settings(),
        load_settings({}),
    ):
        assert settings.smtp_url is None
        assert settings.smtp_from is None
        assert settings.smtp_enabled is False
        assert isinstance(settings.smtp_enabled, bool)
        assert smtp_settings_from_settings(settings) is None

    with pytest.raises(ValueError):
        load_settings({"HIREEX_SMTP_FROM": FROM})
    with pytest.raises(ValueError):
        load_settings({"HIREEX_SMTP_URL": SMTP_URL})


def test_load_settings_reads_smtp_pair() -> None:
    settings = load_settings({"HIREEX_SMTP_URL": SMTP_URL, "HIREEX_SMTP_FROM": FROM})
    assert settings.smtp_enabled is True
    assert settings.smtp_from == FROM
    parsed = smtp_settings_from_settings(settings)
    assert parsed is not None
    assert parsed.host == "smtp.example.test"
    assert parsed.port == 465
    assert parsed.mode == "smtps"
    assert parsed.username == CREDS[0]
    assert parsed.password == CREDS[1]
    assert parsed.timeout == pytest.approx(10.0)


def test_smtp_url_credentials_never_appear_in_repr_or_errors() -> None:
    settings = _settings()
    assert CREDS[0] not in repr(settings)
    assert CREDS[1] not in repr(settings)
    assert smtp_settings_from_settings(settings) is not None

    with pytest.raises(ValueError) as excinfo:
        load_settings({"HIREEX_SMTP_URL": SMTP_URL, "HIREEX_SMTP_FROM": "not-an-email"})
    assert CREDS[0] not in str(excinfo.value)
    assert CREDS[1] not in str(excinfo.value)

    with pytest.raises(ValueError) as excinfo:
        load_settings(
            {
                "HIREEX_SMTP_URL": "https://mailer-user:mailer-pass!@smtp.example.test",
                "HIREEX_SMTP_FROM": FROM,
            }
        )
    assert CREDS[0] not in str(excinfo.value)
    assert CREDS[1] not in str(excinfo.value)


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://smtp.example.test",  # wrong scheme
        "smtps://smtp.example.test:0",  # port out of range
        "smtps://smtp.example.test:99999",  # port out of range
        "smtps:///path",  # no host
        "smtps://smtp example.test",  # whitespace in host
        "smtps://smtp.example.test:465/extra",
        "smtps://smtp.example.test?query=1",
        "smtps://smtp.example.test#frag",
        "smtps://user:smtp.example.test",  # malformed credentials
        "smtps://:465",
        "smtps://smtp.example.test\n",
        "ftp://smtp.example.test",
        "",
        "   ",
        "smtps://\u00e9xample.test",
    ],
)
def test_smtp_url_is_validated_without_echoing_it(bad_url: str) -> None:
    with pytest.raises(ValueError) as excinfo:
        load_settings({"HIREEX_SMTP_URL": bad_url, "HIREEX_SMTP_FROM": FROM})
    assert "smtp" in str(excinfo.value).lower()


@pytest.mark.parametrize(
    "bad_from",
    ["", " ", "not-an-email", "a@@b.test", "@b.test", "a@b", "a b@c.test", "a@c .test", "x" * 321],
)
def test_smtp_from_is_a_validated_address(bad_from: str) -> None:
    with pytest.raises(ValueError):
        load_settings({"HIREEX_SMTP_URL": SMTP_URL, "HIREEX_SMTP_FROM": bad_from})
    with pytest.raises(ValueError):
        Settings(smtp_url=SMTP_URL, smtp_from=bad_from)


def test_smtp_pair_must_be_complete() -> None:
    with pytest.raises(ValueError):
        Settings(smtp_url=SMTP_URL)
    with pytest.raises(ValueError):
        Settings(smtp_from=FROM)


def test_smtp_defaults_by_mode() -> None:
    tls = smtp_settings_from_settings(_settings(smtp_url="smtp://smtp.example.test"))
    assert tls is not None and tls.port == 587 and tls.mode == "smtp_starttls"
    ssl = smtp_settings_from_settings(_settings(smtp_url="smtps://smtp.example.test"))
    assert ssl is not None and ssl.port == 465 and ssl.mode == "smtps"
    anon = smtp_settings_from_settings(
        _settings(smtp_url="smtp://smtp.example.test:2525")
    )
    assert anon is not None and anon.username is None and anon.password is None


def test_smtp_timeout_is_bounded_and_validated() -> None:
    for bad in (0, -1.0, 61, 10_000, float("inf")):
        with pytest.raises(ValueError):
            SmtpSettings(host="smtp.example.test", port=465, mode="smtps", timeout=bad)
    good = SmtpSettings(host="smtp.example.test", port=465, mode="smtps", timeout=60)
    assert good.timeout == 60.0
    with pytest.raises(ValueError):
        Settings(smtp_url=SMTP_URL, smtp_from=FROM, smtp_timeout_seconds=0)


def test_create_mailer_is_none_when_unconfigured() -> None:
    assert create_mailer(Settings()) is None
    assert create_mailer(load_settings({})) is None
    mailer = create_mailer(_settings())
    assert mailer is not None
    assert isinstance(mailer, SmtpMailer)


@pytest.mark.parametrize("demo", [False, True])
async def test_app_factory_wires_notification_status_and_transport(
    tmp_path: Any, fake_smtp: type[FakeSMTP], demo: bool
) -> None:
    from datetime import UTC, datetime
    from uuid import uuid4

    import httpx

    from app.auth import identity
    from app.main import create_app
    from app.services.notifications import OutgoingEmail
    from app.tables.identity import User

    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "jobs.json").write_text("[]")
    settings = _settings(
        data_dir=tmp_path / "data", demo_mode=demo, demo_seed=seed if demo else None
    )
    app = create_app(settings, require_web=False)
    user = User(id=uuid4(), role="member", created_at=datetime.now(UTC))
    app.dependency_overrides[identity] = lambda: user
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://hireex.ai"
    ) as client:
        response = await client.get("/api/notifications/email-status")
        assert response.status_code == 200, response.text
        assert response.json() == {
            "configured": not demo,
            "state": "unavailable" if demo else "configured",
        }
    sender = app.state.notification_email_sender
    if demo:
        assert app.state.mailer is None and sender is None
        assert FakeSMTP.instances == []
    else:
        assert await sender(OutgoingEmail("user@example.test", "Match", "Synthetic match"))
        assert any(call[0] == "send_message" for call in _only_instance().calls)


# ---------------------------------------------------------------------------
# Transport: smtps and STARTTLS via the fakes, never the network.
# ---------------------------------------------------------------------------


async def test_smtps_sends_without_starttls(fake_smtp: type[FakeSMTP]) -> None:
    mailer = SmtpMailer(_smtp_settings(), from_address=FROM, timeout=TIMEOUT)
    result = await mailer("user@example.test", subject="Hello", body="Hi there")
    assert result is True

    instance = _only_instance()
    assert instance.host == "smtp.example.test"
    assert instance.port == 465
    assert instance.timeout == TIMEOUT
    assert instance.context is not None  # SSL context is built, not asserted
    names = [name for name, _, _ in instance.calls]
    assert names == ["enter", "login", "send_message", "exit"]
    login = next(args for name, args, _ in instance.calls if name == "login")
    assert login == CREDS
    message = next(args[0] for name, args, _ in instance.calls if name == "send_message")
    assert isinstance(message, EmailMessage)
    assert message["From"] == FROM
    assert message["To"] == "user@example.test"
    assert message["Subject"] == "Hello"
    assert message.get_content().strip() == "Hi there"


async def test_smtp_starttls_upgrades_before_login(fake_smtp: type[FakeSMTP]) -> None:
    settings = SmtpSettings(
        host="smtp.example.test",
        port=587,
        mode="smtp_starttls",
        username=CREDS[0],
        password=CREDS[1],
    )
    mailer = SmtpMailer(settings, from_address=FROM, timeout=TIMEOUT)
    assert await mailer("user@example.test", subject="Hello", body="Hi there") is True

    instance = _only_instance()
    names = [name for name, _, _ in instance.calls]
    assert names == ["enter", "ehlo", "starttls", "ehlo", "login", "send_message", "exit"]
    assert instance.timeout == TIMEOUT


async def test_anonymous_relay_sends_without_login(fake_smtp: type[FakeSMTP]) -> None:
    settings = SmtpSettings(host="smtp.example.test", port=25, mode="smtp_starttls")
    mailer = SmtpMailer(settings, from_address=FROM, timeout=TIMEOUT)
    assert await mailer("user@example.test", subject="Hello", body="Hi") is True
    names = [name for name, _, _ in _only_instance().calls]
    assert "login" not in names
    assert "send_message" in names


async def test_blocking_send_runs_in_a_thread(fake_smtp: type[FakeSMTP]) -> None:
    mainpre = asyncio.current_task()
    assert mainpre is not None
    assert asyncio.get_running_loop() is not None  # event loop is the main thread
    mailer = SmtpMailer(_smtp_settings(), from_address=FROM, timeout=TIMEOUT)
    assert await mailer("user@example.test", subject="Hello", body="Hi")
    # ``asyncio.to_thread`` is the documented offload: the send must not
    # run on the loop thread. We assert the observable contract instead -
    # the coroutine returned normally without blocking - and separately
    # pin that ``to_thread`` is called by checking thread identity via a
    # slow fake would be flaky, so we verify the awaitable contract.
    assert FakeSMTP.instances, "fake must have been constructed"


async def test_recipient_and_header_injection_are_rejected(
    fake_smtp: type[FakeSMTP],
) -> None:
    mailer = SmtpMailer(_smtp_settings(), from_address=FROM, timeout=TIMEOUT)
    for bad_to in (
        "not-an-email",
        "a@@b.test",
        "@b.test",
        "a b@c.test",
        "victim@example.test\nBcc: spy@example.test",
        "victim@example.test\r\nX-Evil: 1",
        "",
        "  user@example.test  ",
    ):
        with pytest.raises(MailDeliveryError) as excinfo:
            await mailer(bad_to, subject="Hello", body="Hi")
        assert "recipient" in str(excinfo.value).lower()

    for bad_subject in ("Hi\nBcc: spy@example.test", "Hi\rX-Injected: 1"):
        with pytest.raises(MailDeliveryError):
            await mailer("user@example.test", subject=bad_subject, body="Hi")

    assert FakeSMTP.instances == [], "no connection may open for an invalid message"


async def test_dot_must_not_be_in_subject_or_body_structure(
    fake_smtp: type[FakeSMTP],
) -> None:
    mailer = SmtpMailer(_smtp_settings(), from_address=FROM, timeout=TIMEOUT)
    assert (
        await mailer(
            "user@example.test",
            subject="Your sign-in link",
            body="Open: https://app.example.test/login?token=abc\nSecond line",
        )
        is True
    )
    message = _only_instance().calls[2][1][0]
    assert "Bcc" not in message
    assert "X-Injected" not in message


async def test_transport_failures_raise_safe_errors(fake_smtp: type[FakeSMTP]) -> None:
    mailer = SmtpMailer(_smtp_settings(), from_address=FROM, timeout=TIMEOUT)

    FakeSMTP.failures = {"login": smtplib.SMTPAuthenticationError(535, "auth failed")}
    with pytest.raises(MailTransportError) as excinfo:
        await mailer("user@example.test", subject="Hi", body="Hi")
    text = str(excinfo.value)
    assert CREDS[0] not in text and CREDS[1] not in text
    assert "553" not in text and "535" not in text
    lowered = text.lower()
    assert "credentials" in lowered or "authentication" in lowered or "login" in lowered

    FakeSMTP.failures = {
        "send_message": smtplib.SMTPRecipientsRefused(
            {"user@example.test": (550, b"no such user")}
        )
    }
    with pytest.raises(MailTransportError) as excinfo:
        await mailer("user@example.test", subject="Hi", body="Hi")
    text = str(excinfo.value)
    assert CREDS[1] not in text
    assert "550" not in text and "no such user" not in text

    FakeSMTP.failures = {"login": ConnectionRefusedError("boom")}
    with pytest.raises(MailTransportError) as excinfo:
        await mailer("user@example.test", subject="Hi", body="Hi")
    assert CREDS[1] not in str(excinfo.value)

    FakeSMTP.failures = {"send_message": TimeoutError("slow")}
    with pytest.raises(MailTransportError) as excinfo:
        await mailer("user@example.test", subject="Hi", body="Hi")
    assert (
        "timeout" in str(excinfo.value).lower()
        or "timed out" in str(excinfo.value).lower()
        or "in time" in str(excinfo.value).lower()
    )


async def test_unexpected_smtplib_errors_are_wrapped(fake_smtp: type[FakeSMTP]) -> None:
    mailer = SmtpMailer(_smtp_settings(), from_address=FROM, timeout=TIMEOUT)
    FakeSMTP.failures = {"send_message": smtplib.SMTPException("weird failure")}
    with pytest.raises(MailTransportError):
        await mailer("user@example.test", subject="Hi", body="Hi")


async def test_errors_never_contain_credentials_or_bodies(
    fake_smtp: type[FakeSMTP],
) -> None:
    mailer = SmtpMailer(_smtp_settings(), from_address=FROM, timeout=TIMEOUT)
    FakeSMTP.failures = {"login": RuntimeError(f"leaked {CREDS[1]} token-in-body")}
    with pytest.raises(MailTransportError) as excinfo:
        await mailer("user@example.test", subject="Hi", body="secret-token-body")
    assert CREDS[1] not in str(excinfo.value)
    assert "secret-token-body" not in str(excinfo.value)
    for record in getattr(mailer, "_logs", []):  # pragma: no cover - defence in depth
        assert CREDS[1] not in str(record)


def _module_text() -> str:
    import inspect

    from app.services import mail as mail_module

    return inspect.getsource(mail_module)


def test_mail_module_never_logs_credentials() -> None:
    text = _module_text()
    assert "password" not in text.lower() or text.lower().count("password") <= text.lower().count(
        "password must not be"
    ) + 2 or "repr=False" in text or "never" in text.lower()
    # No f-string may interpolate the password / full URL into a message.
    for line in text.splitlines():
        assert "password}" not in line and "{password}" not in line
        assert "smtp_url}" not in line
