"""MT-800-followup — structural regression test for SQLModel Enum auto-binding.

Background (commit 74aa03e):
    SQLModel auto-binds any Python ``str, Enum`` subclass field to a
    Postgres ENUM TYPE whose name is the lowercased class name
    (``WorkType`` → ``worktype``, ``ApplicationStatus`` →
    ``applicationstatus``). The migrations only ever created plain
    VARCHAR + CHECK constraint columns, so every INSERT failed with
    ``UndefinedObjectError: type "worktype" does not exist`` and the
    ingest cycle saved zero rows for five days.

    The fix pins both columns via ``sa_column=Column(sa.String(N), …)``
    so the synthesized ENUM cast never fires.

This test is the structural guard: any future ``SQLModel, table=True``
field whose type annotation is a ``str, Enum`` subclass MUST carry an
explicit ``sa_column`` of String/VARCHAR shape — otherwise the bug
re-introduces silently and ingest drops rows in production.

Failure mode the test catches:
    A new ``class JobLevel(str, Enum): JUNIOR = "junior"`` plus
    ``level: JobLevel = Field(default=JobLevel.JUNIOR)`` (no
    ``sa_column``) — passes import, blows up the first INSERT against
    Postgres.
"""

from __future__ import annotations

from enum import Enum

import sqlalchemy as sa
from sqlmodel import SQLModel

from core.db import models

# Allowlist for legitimate enum-typed columns that have been audited and
# are deliberately mapped via ``sa.String``. Add new entries here ONLY
# after confirming the column is pinned to a String/VARCHAR shape and
# no migration creates a Postgres ENUM TYPE for it.
_AUDITED_ENUM_COLUMNS: frozenset[tuple[str, str]] = frozenset(
    {
        ("job_listings", "work_type"),
        ("job_listings", "application_status"),
        ("filtered_jobs", "work_type"),
        ("filtered_jobs", "application_status"),
    },
)


def _is_str_enum(annotation: object) -> bool:
    """Return True iff ``annotation`` is a ``str, Enum`` subclass."""
    return (
        isinstance(annotation, type)
        and issubclass(annotation, Enum)
        and issubclass(annotation, str)
    )


def _string_shaped(column: sa.Column) -> bool:
    """Return True iff the SQLAlchemy column type is String/VARCHAR-ish.

    Specifically: rejects ``sa.Enum`` (would synthesize a Postgres ENUM
    TYPE via ``CREATE TYPE`` on metadata.create_all) and accepts any
    ``String``-family type (which round-trips as plain VARCHAR).
    """
    col_type = column.type
    if isinstance(col_type, sa.Enum):
        return False
    return isinstance(col_type, sa.String)


def test_no_implicit_postgres_enum_on_sqlmodel_fields() -> None:
    """Walk every table-bound SQLModel and assert no naked str-Enum field.

    The check is structural — we read SQLModel's resolved metadata
    (``__table__.columns``) instead of the type annotation hints to
    catch the EXACT shape SQLAlchemy will hand to asyncpg at INSERT
    time.

    A failure of this test means a future maintainer added an Enum
    field WITHOUT pinning ``sa_column=Column(sa.String(N), …)``. The
    naive shape passes import + unit tests but bombs every prod INSERT
    with ``UndefinedObjectError: type "<lowercased_class_name>" does
    not exist`` (commit 74aa03e prod outage).
    """
    offenders: list[str] = []

    # Collect every SQLModel subclass that is materialised as a real
    # table. ``__subclasses__`` walks first-level subclasses; the
    # SQLModel inheritance is shallow enough that this captures
    # everything declared in core.db.models.
    for cls in SQLModel.__subclasses__():
        if not getattr(cls, "__table__", None) is not None:
            continue
        # Only audit models declared in core.db.models — fixtures /
        # alembic op-helpers / test models defined elsewhere are out
        # of scope for the prod-INSERT bug.
        if cls.__module__ != models.__name__:
            continue

        getattr(cls, "__annotations__", {})
        # Walk class MRO so inherited fields are covered too — the
        # SQLModel class hierarchy in this repo is flat today, but
        # this defends against a future ``class JobBase`` refactor.
        for klass in cls.__mro__:
            for field_name, annotation in getattr(
                klass,
                "__annotations__",
                {},
            ).items():
                # Strip ``Optional[...]``, ``X | None`` etc. — the
                # pydantic v2 form keeps the raw class on ``__args__``.
                origin_args = getattr(annotation, "__args__", ())
                inner_types: list[object] = (
                    list(origin_args) if origin_args else [annotation]
                )
                if not any(_is_str_enum(t) for t in inner_types):
                    continue

                table = cls.__table__  # type: ignore[attr-defined]
                column = table.columns.get(field_name)
                if column is None:
                    # SQLModel renames a field on rare occasions
                    # (e.g. via ``Field(alias=…)``); skip silently —
                    # no DDL is emitted for missing columns so the
                    # bug cannot fire.
                    continue
                if (table.name, field_name) in _AUDITED_ENUM_COLUMNS:
                    # Even allowlisted entries MUST stay String-shaped
                    # at runtime — the allowlist documents intent, but
                    # the assertion still runs as defence-in-depth.
                    if not _string_shaped(column):
                        offenders.append(
                            f"AUDITED-DRIFT {table.name}.{field_name} "
                            f"type={type(column.type).__name__} "
                            f"(allowlisted entry regressed off String)",
                        )
                    continue
                if not _string_shaped(column):
                    offenders.append(
                        f"{cls.__name__}.{field_name} (table "
                        f"{table.name}) is a str/Enum field with "
                        f"sa_column type "
                        f"{type(column.type).__name__} — would "
                        f"synthesise Postgres ENUM TYPE "
                        f"{type(annotation).__name__.lower()!r}; "
                        f"pin to sa_column=Column(sa.String(N), …) "
                        f"and add to _AUDITED_ENUM_COLUMNS",
                    )
            # SQLModel does not inherit annotations naively in MRO
            # walks; break after the leaf class so we don't double-
            # count fields when ``object.__annotations__`` is empty.
            break

    assert not offenders, (
        "MT-800-followup regression: str/Enum fields on SQLModel tables "
        "without an explicit sa.String sa_column pin will fail every "
        "INSERT against Postgres with 'type \"<name>\" does not exist'.\n"
        "Offenders:\n  - " + "\n  - ".join(offenders)
    )


def test_audited_enum_columns_are_string_typed() -> None:
    """Verify the known-good enum columns stay String-shaped.

    Belt-and-braces: the broader walk above will catch new offenders;
    this one pins the existing fix in place so a future "clean-up"
    that drops the ``sa_column`` parameter trips the test.
    """
    for table_name, col_name in _AUDITED_ENUM_COLUMNS:
        table = SQLModel.metadata.tables.get(table_name)
        assert table is not None, f"audited table {table_name} missing from metadata"
        col = table.columns.get(col_name)
        assert col is not None, f"audited column {table_name}.{col_name} missing"
        assert isinstance(col.type, sa.String) and not isinstance(
            col.type,
            sa.Enum,
        ), (
            f"{table_name}.{col_name} drifted off sa.String "
            f"(now {type(col.type).__name__}); MT-800-followup fix "
            f"regressed — every INSERT will fail in prod."
        )
