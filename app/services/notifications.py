"""Notification decisions, quiet hours, and the email boundary.

Every decision is stored on the notification row at creation time: whether the
in-app record is available now or deferred until quiet hours end, and what
happened to email (not requested, unavailable because no sender or recipient is
configured, sent, failed, or suppressed until quiet hours end). A reader never
derives those states; it reads them.

Quiet hours are a half-open local window ``[start, end)`` in the user's IANA
timezone. The window may wrap midnight. Quiet hours never drop a notification:
the in-app record is stored with a ``deliver_after`` timestamp and appears in
the inbox once the window ends. Email is not attempted inside the window.

Email is sent only when the caller injected a sender *and* the user stored a
recipient address. The only production sender is the SMTP transport in
``app.services.mail`` (installed by ``create_app``); no "sent" state exists
that was not produced by an accepted send. An ``email_configured()`` probe
lets an operator surface the truth ("not configured") instead of a silent
failure.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator
from sqlalchemy import ColumnElement, Text, and_, func, not_, or_, select, text, tuple_, update
from sqlalchemy import cast as sql_cast
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult

from app.db import session_scope
from app.tables.jobs import JobPostingRow
from app.tables.notifications import (
    TOPICS,
    NotificationPreferencesRow,
    NotificationRow,
)
from domain.job_query import closed_expression, listed_conditions
from domain.search_brief import source_name

Topic = Literal["good_match", "alerts", "digest"]
DigestFrequency = Literal["off", "daily", "weekly"]

MAX_PAGE_SIZE = 20
MAX_TITLE = 200
MAX_BODY = 4000
MAX_LINK = 2048
MAX_DEDUP_KEY = 300
MAX_EMAIL = 320
TOKEN_VERSION = "v1"

_EMAIL_LIKE = (
    "abcdefghijklmnopqrstuvwxyz"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "0123456789"
    ".!#$%&'*+/=?^_`{|}~@-"
)


class InvalidPreferences(ValueError):
    """A preference document that cannot be stored as given."""


class InvalidUnsubscribeToken(ValueError):
    """A signed unsubscribe token that is malformed, forged, or unknown."""


class UnknownNotification(LookupError):
    """No notification with that id belongs to this user."""


def _validate_timezone(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 64:
        raise ValueError("timezone must be a non-empty IANA name of at most 64 characters")
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("timezone must be a known IANA timezone name") from None
    return value


class TopicPreference(BaseModel):
    """One topic's two independent channels. Both start off."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    in_app: StrictBool = False
    email: StrictBool = False


class QuietHours(BaseModel):
    """A wrapping-or-not local window; both bounds absent means disabled."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    start_minute: int | None = None
    end_minute: int | None = None
    timezone: str = "UTC"

    @field_validator("start_minute", "end_minute")
    @classmethod
    def _minute_range(cls, value: int | None) -> int | None:
        if value is not None and not (0 <= value <= 1439):
            raise ValueError("quiet hour minute must be between 0 and 1439")
        return value

    @field_validator("timezone", mode="before")
    @classmethod
    def _known_timezone(cls, value: object) -> str:
        return _validate_timezone(value)

    @model_validator(mode="after")
    def _consistent(self) -> QuietHours:
        if (self.start_minute is None) != (self.end_minute is None):
            raise ValueError("quiet hours need both a start and an end")
        if self.start_minute is not None and self.start_minute == self.end_minute:
            raise ValueError("quiet hours start and end must differ")
        return self

    @property
    def enabled(self) -> bool:
        return self.start_minute is not None and self.end_minute is not None


def default_topics() -> dict[str, TopicPreference]:
    return {topic: TopicPreference() for topic in TOPICS}


def _validate_email(value: object) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError("email_address must be a string")
    if len(value) > MAX_EMAIL:
        raise ValueError(f"email_address must be at most {MAX_EMAIL} characters")
    if value.count("@") != 1 or value.startswith("@") or value.endswith("@"):
        raise ValueError("email_address must be a single address")
    if any(character not in _EMAIL_LIKE for character in value):
        raise ValueError("email_address contains unsupported characters")
    return value


class NotificationPreferences(BaseModel):
    """The complete opt-in document; a fresh account sends nothing."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    topics: dict[str, TopicPreference] = Field(default_factory=default_topics)
    quiet_hours: QuietHours = Field(default_factory=QuietHours)
    digest_frequency: DigestFrequency = "off"
    email_address: str | None = None

    @field_validator("topics")
    @classmethod
    def _known_topics(
        cls, value: dict[str, TopicPreference]
    ) -> dict[str, TopicPreference]:
        unknown = set(value) - set(TOPICS)
        if unknown:
            raise ValueError(f"unknown notification topic: {sorted(unknown)[0]}")
        return value

    @field_validator("email_address", mode="before")
    @classmethod
    def _email(cls, value: object) -> str | None:
        return _validate_email(value)

    @model_validator(mode="after")
    def _complete(self) -> NotificationPreferences:
        merged = default_topics()
        merged.update(self.topics)
        object.__setattr__(self, "topics", merged)
        return self

    def channels(self, topic: Topic) -> TopicPreference:
        return self.topics.get(topic, TopicPreference())


class QuietHoursPatch(BaseModel):
    """Full replacement of the window; omitted fields keep their values."""

    model_config = ConfigDict(extra="forbid")

    start_minute: int | None = None
    end_minute: int | None = None
    timezone: str | None = None


class PreferencePatch(BaseModel):
    """The only writable surface. Topics merge per topic; everything else replaces."""

    model_config = ConfigDict(extra="forbid")

    topics: dict[str, TopicPreference] | None = None
    quiet_hours: QuietHoursPatch | None = None
    digest_frequency: DigestFrequency | None = None
    email_address: str | None = None

    @field_validator("topics")
    @classmethod
    def _known_topics(
        cls, value: dict[str, TopicPreference] | None
    ) -> dict[str, TopicPreference] | None:
        if value is None:
            return None
        unknown = set(value) - set(TOPICS)
        if unknown:
            raise ValueError(f"unknown notification topic: {sorted(unknown)[0]}")
        return value

    @field_validator("email_address", mode="before")
    @classmethod
    def _email(cls, value: object) -> str | None:
        return _validate_email(value)


@dataclass(frozen=True)
class OutgoingEmail:
    recipient: str
    subject: str
    body: str


EmailSender = Callable[[OutgoingEmail], Awaitable[bool]]


@dataclass(frozen=True)
class RecordOutcome:
    status: Literal[
        "created",
        "duplicate",
        "opted_out",
        "below_threshold",
        "closed",
    ]
    notification_id: UUID | None = None
    delivery_state: str | None = None
    email_state: str | None = None
    deliver_after: datetime | None = None


@dataclass(frozen=True)
class NotificationPage:
    items: list[NotificationRow]
    unread: int
    next_cursor: str | None


def quiet_hours_end(now: datetime, quiet: QuietHours) -> datetime | None:
    """Return the UTC instant quiet hours end, or ``None`` outside the window.

    ``now`` must be timezone-aware; a naive value is rejected rather than being
    silently interpreted in the process timezone. The window is half-open, so
    the end minute itself is already outside it.
    """

    if not quiet.enabled:
        return None
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    local = now.astimezone(ZoneInfo(quiet.timezone))
    minute = local.hour * 60 + local.minute
    start = quiet.start_minute
    end = quiet.end_minute
    assert start is not None and end is not None
    if start < end:
        if not (start <= minute < end):
            return None
        end_local = local.replace(
            hour=end // 60, minute=end % 60, second=0, microsecond=0
        )
    elif minute >= start:
        end_local = (local + timedelta(days=1)).replace(
            hour=end // 60, minute=end % 60, second=0, microsecond=0
        )
    elif minute < end:
        end_local = local.replace(
            hour=end // 60, minute=end % 60, second=0, microsecond=0
        )
    else:
        return None
    return end_local.astimezone(UTC)


def next_digest_after(now: datetime, frequency: DigestFrequency) -> datetime | None:
    """The next scheduled digest instant for an enabled frequency."""

    if frequency == "off":
        return None
    if frequency == "daily":
        return now + timedelta(days=1)
    return now + timedelta(days=7)


def _default_preferences() -> NotificationPreferences:
    return NotificationPreferences()


def _preferences_from_row(row: NotificationPreferencesRow | None) -> NotificationPreferences:
    if row is None:
        return _default_preferences()
    topics: dict[str, Any] = {}
    for topic, entry in (row.topics or {}).items():
        if topic in TOPICS and isinstance(entry, Mapping):
            topics[topic] = {
                "in_app": bool(entry.get("in_app", False)),
                "email": bool(entry.get("email", False)),
            }
    return NotificationPreferences.model_validate(
        {
            "topics": topics,
            "quiet_hours": {
                "start_minute": row.quiet_hours_start_minute,
                "end_minute": row.quiet_hours_end_minute,
                "timezone": row.quiet_hours_timezone,
            },
            "digest_frequency": row.digest_frequency,
            "email_address": row.email_address,
        }
    )


def apply_preference_patch(
    current: NotificationPreferences, patch: PreferencePatch
) -> NotificationPreferences:
    """Merge a patch into the committed document and revalidate it."""

    changes = patch.model_dump(exclude_unset=True)
    document: dict[str, Any] = current.model_dump(mode="python")
    if changes.get("topics") is not None:
        merged = dict(document["topics"])
        for topic, value in changes["topics"].items():
            merged[topic] = value
        document["topics"] = merged
    if changes.get("quiet_hours") is not None:
        merged_quiet = dict(document["quiet_hours"])
        for key, value in changes["quiet_hours"].items():
            if key == "timezone" and value is None:
                continue
            merged_quiet[key] = value
        document["quiet_hours"] = merged_quiet
    if "digest_frequency" in changes and changes["digest_frequency"] is not None:
        document["digest_frequency"] = changes["digest_frequency"]
    if "email_address" in changes:
        document["email_address"] = changes["email_address"]
    return NotificationPreferences.model_validate(document)


def _encode_cursor(row: NotificationRow) -> str:
    raw = f"{row.created_at.isoformat()}|{row.id}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        stamp, separator, identifier = raw.partition("|")
        moment = datetime.fromisoformat(stamp)
        if not separator or moment.tzinfo is None:
            raise ValueError
        return moment, UUID(identifier)
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise ValueError("notification cursor is malformed") from None


def _truncate(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)] + "\u2026"


class NotificationService:
    """Durable notification decisions for one configured installation."""

    def __init__(
        self,
        secret: str,
        *,
        email_sender: EmailSender | None = None,
    ) -> None:
        if not isinstance(secret, str) or len(secret) < 16:
            raise ValueError("notification secret must be at least 16 characters")
        self._secret = secret.encode("utf-8")
        self._sender = email_sender

    # -- preferences -------------------------------------------------------

    def email_configured(self) -> bool:
        return self._sender is not None

    async def get_preferences(self, user_id: UUID) -> NotificationPreferences:
        async with session_scope(user_id=user_id) as session:
            row = await session.get(NotificationPreferencesRow, user_id)
            return _preferences_from_row(row)

    async def update_preferences(
        self, user_id: UUID, patch: PreferencePatch
    ) -> NotificationPreferences:
        async with session_scope(user_id=user_id) as session:
            row = await session.get(NotificationPreferencesRow, user_id)
            current = _preferences_from_row(row)
            updated = apply_preference_patch(current, patch)
            document = updated.model_dump(mode="json")
            topics = {
                topic: {
                    "in_app": bool(value["in_app"]),
                    "email": bool(value["email"]),
                }
                for topic, value in document["topics"].items()
            }
            quiet = document["quiet_hours"]
            values = {
                "user_id": user_id,
                "topics": topics,
                "quiet_hours_start_minute": quiet["start_minute"],
                "quiet_hours_end_minute": quiet["end_minute"],
                "quiet_hours_timezone": quiet["timezone"],
                "digest_frequency": document["digest_frequency"],
                "email_address": document["email_address"],
            }
            statement = pg_insert(NotificationPreferencesRow).values(**values)
            statement = statement.on_conflict_do_update(
                index_elements=["user_id"],
                set_={
                    "topics": topics,
                    "quiet_hours_start_minute": quiet["start_minute"],
                    "quiet_hours_end_minute": quiet["end_minute"],
                    "quiet_hours_timezone": quiet["timezone"],
                    "digest_frequency": document["digest_frequency"],
                    "email_address": document["email_address"],
                    "updated_at": func.now(),
                },
            )
            await session.execute(statement)
            return updated

    # -- production --------------------------------------------------------

    async def record(
        self,
        user_id: UUID,
        topic: Topic,
        *,
        title: str,
        body: str = "",
        link: str | None = None,
        dedup_key: str | None = None,
        now: datetime | None = None,
    ) -> RecordOutcome:
        """Decide and store one notification; callers never pass delivery state."""

        moment = _aware(now)
        if topic not in TOPICS:
            raise ValueError("unknown notification topic")
        if not title or len(title) > MAX_TITLE:
            raise ValueError(f"title must be 1..{MAX_TITLE} characters")
        if len(body) > MAX_BODY:
            raise ValueError(f"body must be at most {MAX_BODY} characters")
        if link is not None and len(link) > MAX_LINK:
            raise ValueError(f"link must be at most {MAX_LINK} characters")
        if dedup_key is not None and (not dedup_key or len(dedup_key) > MAX_DEDUP_KEY):
            raise ValueError(f"dedup_key must be 1..{MAX_DEDUP_KEY} characters")

        async with session_scope(user_id=user_id) as session:
            preferences = _preferences_from_row(
                await session.get(NotificationPreferencesRow, user_id)
            )
            channels = preferences.channels(topic)
            if topic == "digest" and preferences.digest_frequency == "off":
                return RecordOutcome(status="opted_out")
            if not channels.in_app and not channels.email:
                return RecordOutcome(status="opted_out")

            quiet_until = quiet_hours_end(moment, preferences.quiet_hours)

            in_app = channels.in_app
            if not in_app:
                delivery_state = "not_requested"
                deliver_after = moment
            elif quiet_until is not None:
                delivery_state = "deferred_quiet_hours"
                deliver_after = quiet_until
            else:
                delivery_state = "delivered"
                deliver_after = moment

            email_possible = (
                channels.email
                and preferences.email_address is not None
                and self._sender is not None
            )
            if not channels.email:
                email_state = "not_requested"
                email_after = None
            elif not email_possible:
                email_state = "unavailable"
                email_after = None
            elif quiet_until is not None:
                email_state = "suppressed_quiet_hours"
                email_after = quiet_until
            else:
                email_state = "pending"
                email_after = None

            statement = pg_insert(NotificationRow).values(
                user_id=user_id,
                topic=topic,
                title=title,
                body=body,
                link=link,
                dedup_key=dedup_key,
                in_app=in_app,
                delivery_state=delivery_state,
                deliver_after=deliver_after,
                email_state=email_state,
                email_after=email_after,
                created_at=moment,
            )
            returning_statement = statement.on_conflict_do_nothing(
                index_elements=["user_id", "dedup_key"],
                index_where=text("dedup_key IS NOT NULL AND dismissed_at IS NULL"),
            ).returning(NotificationRow.id)
            notification_id = (await session.execute(returning_statement)).scalar_one_or_none()
            if notification_id is None:
                return RecordOutcome(status="duplicate")

            if email_state == "pending":
                email_state = await self._send_email(
                    session,
                    notification_id,
                    recipient=preferences.email_address or "",
                    title=title,
                    body=body,
                )

            return RecordOutcome(
                status="created",
                notification_id=notification_id,
                delivery_state=delivery_state,
                email_state=email_state,
                deliver_after=deliver_after,
            )

    async def _send_email(
        self,
        session: Any,
        notification_id: UUID,
        *,
        recipient: str,
        title: str,
        body: str,
    ) -> str:
        assert self._sender is not None
        message = OutgoingEmail(recipient=recipient, subject=title, body=body)
        try:
            accepted = await self._sender(message)
        except Exception:
            accepted = False
        state = "sent" if accepted else "failed"
        await session.execute(
            text("UPDATE notifications SET email_state = :state WHERE id = :id"),
            {"state": state, "id": notification_id},
        )
        return state

    async def record_good_match(
        self,
        user_id: UUID,
        *,
        posting_id: UUID,
        title: str,
        company: str,
        score: float,
        threshold: float,
        link: str | None = None,
        now: datetime | None = None,
    ) -> RecordOutcome:
        """Notify only about a posting that reached the caller's threshold.

        A score below the threshold is not a "good match" and produces no row,
        no email and no unread badge. The dedup key is the posting, so an open
        notice is not duplicated; dismissing it allows a future one.
        """

        if score < threshold:
            return RecordOutcome(status="below_threshold")
        heading = _truncate(f"New match: {title} at {company}", MAX_TITLE)
        body = f"A posting at {company} reached your match threshold."
        async with session_scope(user_id=user_id) as session:
            posting = await session.get(JobPostingRow, posting_id)
            if posting is not None and await session.scalar(select(closed_expression(posting_id))):
                return RecordOutcome(status="closed")
        if posting is not None:
            body = _truncate(body, MAX_BODY // 2) + (
                f" Source: {source_name(posting.source)} {posting.url}"
            )
            if len(posting.url) <= MAX_LINK:
                link = link or posting.url
        return await self.record(
            user_id,
            "good_match",
            title=heading,
            body=body,
            link=link,
            dedup_key=f"good_match:{posting_id}",
            now=now,
        )

    async def record_open_alert(
        self,
        user_id: UUID,
        *,
        alert_id: UUID,
        title: str,
        body: str = "",
        link: str | None = None,
        now: datetime | None = None,
    ) -> RecordOutcome:
        """One open alert per alert id; a dismissed alert may notify again."""

        return await self.record(
            user_id,
            "alerts",
            title=_truncate(title, MAX_TITLE),
            body=body,
            link=link,
            dedup_key=f"alerts:{alert_id}",
            now=now,
        )

    # -- inbox -------------------------------------------------------------

    async def list_notifications(
        self,
        user_id: UUID,
        *,
        limit: int = MAX_PAGE_SIZE,
        cursor: str | None = None,
        now: datetime | None = None,
    ) -> NotificationPage:
        """Visible in-app records, newest first, with a truthful unread count."""

        moment = _aware(now)
        if not 1 <= limit <= MAX_PAGE_SIZE:
            raise ValueError(f"limit must be between 1 and {MAX_PAGE_SIZE}")
        async with session_scope(user_id=user_id) as session:
            statement = select(NotificationRow).where(
                NotificationRow.user_id == user_id,
                NotificationRow.in_app.is_(True),
                NotificationRow.dismissed_at.is_(None),
                NotificationRow.deliver_after <= moment,
                *[not_(notice) for notice in withheld_notices()],
            )
            if cursor is not None:
                created_at, identifier = _decode_cursor(cursor)
                statement = statement.where(
                    tuple_(NotificationRow.created_at, NotificationRow.id)
                    < (created_at, identifier)
                )
            statement = statement.order_by(
                NotificationRow.created_at.desc(), NotificationRow.id.desc()
            ).limit(limit + 1)
            rows = list((await session.scalars(statement)).all())
            next_cursor = None
            if len(rows) > limit:
                rows = rows[:limit]
                next_cursor = _encode_cursor(rows[-1])
            unread = await self._unread(session, user_id, moment)
            return NotificationPage(items=rows, unread=unread, next_cursor=next_cursor)

    async def unread_count(
        self, user_id: UUID, *, now: datetime | None = None
    ) -> int:
        async with session_scope(user_id=user_id) as session:
            return await self._unread(session, user_id, _aware(now))

    async def _unread(self, session: Any, user_id: UUID, moment: datetime) -> int:
        statement = select(func.count()).select_from(NotificationRow).where(
            NotificationRow.user_id == user_id,
            NotificationRow.in_app.is_(True),
            NotificationRow.dismissed_at.is_(None),
            NotificationRow.read_at.is_(None),
            NotificationRow.deliver_after <= moment,
            *[not_(notice) for notice in withheld_notices()],
        )
        return int((await session.scalar(statement)) or 0)

    async def mark_read(
        self, user_id: UUID, notification_id: UUID, *, now: datetime | None = None
    ) -> NotificationRow:
        return await self._transition(
            user_id, notification_id, "read_at", _aware(now)
        )

    async def dismiss(
        self, user_id: UUID, notification_id: UUID, *, now: datetime | None = None
    ) -> NotificationRow:
        return await self._transition(
            user_id, notification_id, "dismissed_at", _aware(now)
        )

    async def _transition(
        self, user_id: UUID, notification_id: UUID, column: str, moment: datetime
    ) -> NotificationRow:
        async with session_scope(user_id=user_id) as session:
            row = await session.get(NotificationRow, notification_id)
            if row is None or row.user_id != user_id:
                raise UnknownNotification(str(notification_id))
            if column == "read_at":
                if row.read_at is None:
                    row.read_at = moment
            else:
                row.dismissed_at = moment
            await session.flush()
            await session.refresh(row)
            return row

    async def mark_all_read(self, user_id: UUID, *, now: datetime | None = None) -> int:
        return await self._transition_all(user_id, "read_at", _aware(now))

    async def dismiss_all(self, user_id: UUID, *, now: datetime | None = None) -> int:
        return await self._transition_all(user_id, "dismissed_at", _aware(now))

    async def _transition_all(
        self, user_id: UUID, column: str, moment: datetime
    ) -> int:
        target = (
            NotificationRow.read_at if column == "read_at" else NotificationRow.dismissed_at
        )
        condition: ColumnElement[bool] = NotificationRow.dismissed_at.is_(None)
        if column == "read_at":
            condition = condition & NotificationRow.read_at.is_(None)
        async with session_scope(user_id=user_id) as session:
            result = await session.execute(
                update(NotificationRow)
                .where(NotificationRow.user_id == user_id, condition)
                .values({target: moment})
            )
            return int(cast("CursorResult[Any]", result).rowcount or 0)

    # -- signed unsubscribe ------------------------------------------------

    def sign_unsubscribe(self, user_id: UUID, topic: Topic) -> str:
        if topic not in TOPICS:
            raise ValueError("unknown notification topic")
        payload = f"{TOKEN_VERSION}:{user_id}:{topic}".encode()
        encoded = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
        signature = hmac.new(self._secret, payload, hashlib.sha256).hexdigest()
        return f"{encoded}.{signature}"

    def verify_unsubscribe(self, token: str) -> tuple[UUID, Topic]:
        try:
            encoded, separator, signature = token.partition(".")
            if not separator:
                raise ValueError
            padded = encoded + "=" * (-len(encoded) % 4)
            payload = base64.urlsafe_b64decode(padded.encode("ascii"))
            expected = hmac.new(self._secret, payload, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(signature, expected):
                raise ValueError
            version, user_id, topic = payload.decode("utf-8").split(":")
        except (ValueError, binascii.Error, UnicodeDecodeError):
            raise InvalidUnsubscribeToken("unsubscribe token is invalid") from None
        if version != TOKEN_VERSION or topic not in TOPICS:
            raise InvalidUnsubscribeToken("unsubscribe token is invalid")
        try:
            identifier = UUID(user_id)
        except ValueError:
            raise InvalidUnsubscribeToken("unsubscribe token is invalid") from None
        return identifier, topic  # type: ignore[return-value]

    async def unsubscribe(self, token: str) -> tuple[UUID, Topic]:
        """Disable both channels of one topic from a signed, login-free token."""

        user_id, topic = self.verify_unsubscribe(token)
        await self.update_preferences(
            user_id,
            PreferencePatch(topics={topic: TopicPreference(in_app=False, email=False)}),
        )
        return user_id, topic


def withheld_notices() -> list[ColumnElement[bool]]:
    """Match notices about a removed employer's posting, as the purge does."""

    listed = listed_conditions(JobPostingRow)
    if not listed:
        return []
    posting_id = sql_cast(JobPostingRow.id, Text)
    words = func.concat(" ", NotificationRow.body, " ")
    return [
        select(JobPostingRow.id)
        .where(
            not_(and_(*listed)),
            or_(
                NotificationRow.dedup_key == func.concat("good_match:", posting_id),
                NotificationRow.link == JobPostingRow.url,
                func.strpos(func.concat(NotificationRow.link, " ", NotificationRow.body),
                            posting_id) > 0,
                func.strpos(words, func.concat(" ", JobPostingRow.url, " ")) > 0,
            ),
        )
        .exists()
    ]


def _aware(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return now

