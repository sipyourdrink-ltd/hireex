"""SQLite DDL for the Postgres-only column types used by the models.

A few unit tests build ``users`` / ``user_sessions`` on in-memory SQLite.
The models declare Postgres types (``INET``, ``JSONB``, ``CITEXT``) that
the SQLite compiler cannot render. Importing this module registers a
SQLite-only rendering for each so ``metadata.create_all`` succeeds; the
Postgres DDL is untouched.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import event
from sqlalchemy.dialects.postgresql import CITEXT, INET, JSONB
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.ext.compiler import compiles


@compiles(INET, "sqlite")
def _inet_sqlite(_type: Any, _compiler: Any, **_kw: Any) -> str:
    return "TEXT"


@compiles(CITEXT, "sqlite")
def _citext_sqlite(_type: Any, _compiler: Any, **_kw: Any) -> str:
    return "TEXT COLLATE NOCASE"


@compiles(JSONB, "sqlite")
def _jsonb_sqlite(_type: Any, _compiler: Any, **_kw: Any) -> str:
    return "JSON"


def add_set_config(engine: AsyncEngine) -> None:
    """Give SQLite a ``set_config(name, value, is_local)`` stand-in.

    The auth dependency stamps the row-level-security context with
    Postgres ``set_config``. SQLite has no session settings and no
    policies, so the stand-in only returns the value, as Postgres does.
    """

    @event.listens_for(engine.sync_engine, "connect")
    def _register(dbapi_conn: Any, _record: Any) -> None:
        dbapi_conn.create_function(
            "set_config",
            3,
            lambda _name, value, _is_local: value,
        )
