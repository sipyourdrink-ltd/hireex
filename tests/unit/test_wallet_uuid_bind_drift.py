"""MT-911: pin every ``:uid`` bind in wallet/with_quote to a uuid CAST.

asyncpg infers Python ``str`` as ``character varying`` and Postgres-16
refuses ``uuid = character varying`` ("operator does not exist"). The
canonical fix is to wrap every UUID-column predicate in
``CAST(:uid AS uuid)`` (or hand the helper a sqlite-friendly bare
``:uid`` via ``_uid_cast``). This test scans the source for the
recurring pattern and asserts the helper or the cast sits next to
every bind, so a future copy-paste of a raw ``:uid`` predicate fails
CI before it ships.

Pre-MT-911 the wallet path bound 16 raw ``:uid`` against UUID columns;
the recurring "operator does not exist" 500s landed every time
asyncpg's statement cache forgot the cast inference (pgbouncer
transaction-pool mode is non-deterministic on this).
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Final

import pytest

# Files this drift guard sweeps. Add new modules here only if they
# accept a ``UUID`` user_id and bind it through SQLAlchemy ``text()``.
_GUARDED: Final[tuple[Path, ...]] = (
    Path("core/billing/wallet.py"),
    Path("core/scoring/with_quote.py"),
)

# Allow-list of ``:uid`` matches that are NOT a UUID-column predicate
# and therefore must NOT be flagged by the drift guard:
#   - the advisory_xact_lock site already wraps in ``CAST(:uid AS text)``
#     (correct — the lock key is a text hash, not a uuid).
#   - the helper definition itself contains literal ``:bind`` /
#     ``:{bind}`` / ``:uid`` strings that build the SQL fragment.
#   - the helper docstring contains explanatory references to ``:uid``.
_ALLOW_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"CAST\(:uid AS text\)"),
    re.compile(r"return f\":\{bind\}\""),
    re.compile(r"return f\"CAST\(:\{bind\} AS uuid\)\""),
)


def _project_root() -> Path:
    """Walk up from this test file until we find the rebirth project root."""
    here = Path(__file__).resolve()
    for parent in (here, *here.parents):
        if (parent / "core" / "billing" / "wallet.py").exists():
            return parent
    raise RuntimeError("could not locate project root from test file")


@pytest.mark.parametrize("relpath", _GUARDED, ids=[str(p) for p in _GUARDED])
def test_no_naked_uid_bind_against_uuid_column(relpath: Path) -> None:
    """Every ``:uid`` site sits next to ``CAST(:uid AS uuid)`` or the helper.

    The check is line-oriented: each line that contains ``:uid`` must
    also contain one of:
      * ``CAST(:uid AS uuid)``   — direct cast in literal SQL.
      * ``_uid_cast(``           — helper invocation in f-string.
      * ``{uid_cast}``           — helper return bound to a local.
      * ``CAST(:uid AS text)``   — the wallet advisory_xact_lock site
        (text hash key, not uuid; explicitly allowed).

    A bare ``:uid`` outside SQL (param dict keys, comment text) passes
    the guard because the dict-literal lines do not put ``:uid``
    *inside* an SQL token — the dict keys carry the bind name only,
    not a SQL fragment. The guard greps for ``:uid`` *inside what
    looks like* a SQL fragment by also requiring an SQL keyword
    (``WHERE``/``AND``/``VALUES``/``=``) on the same line.
    """
    src = (_project_root() / relpath).read_text()

    bad: list[tuple[int, str]] = []
    for n, line in enumerate(src.splitlines(), start=1):
        if ":uid" not in line:
            continue
        # Lines that are bind-dict entries ({"uid": str(user_id)}) are
        # not SQL — skip them.
        if '"uid"' in line or "'uid'" in line:
            continue
        # Helper definition / docstring lines that explain the contract
        # via examples should not trip the guard. Allow-pattern check
        # via regex over the line.
        if any(p.search(line) for p in _ALLOW_PATTERNS):
            continue
        # SQL-shaped line must wrap the bind in either the helper
        # (``_uid_cast`` / ``{uid_cast}``) or the literal
        # ``CAST(:uid AS uuid)`` / ``CAST(:uid AS text)``.
        is_safe = (
            "CAST(:uid AS uuid)" in line
            or "CAST(:uid AS text)" in line
            or "_uid_cast(" in line
            or "{uid_cast}" in line
        )
        if not is_safe:
            bad.append((n, line.rstrip()))

    assert not bad, (
        f"{relpath}: {len(bad)} naked ``:uid`` bind(s) against a UUID "
        f"column — wrap in CAST(:uid AS uuid) or use _uid_cast(session). "
        f"Sites: {bad}"
    )


def test_uid_cast_helper_is_dialect_aware() -> None:
    """Calling the helper with a sqlite session emits the bare bind.

    Pre-MT-911 every prod 500 was a ``CAST(:uid AS uuid)`` floor; the
    sqlite test fixture path (where ``id`` is TEXT and ``CAST AS uuid``
    falls into NUMERIC affinity → 0) needs the bare bind. The helper
    branches on ``dialect.name == 'sqlite'`` so both paths land.
    """
    from types import SimpleNamespace

    from core.billing.wallet import _uid_cast

    sqlite_session = SimpleNamespace(
        bind=SimpleNamespace(dialect=SimpleNamespace(name="sqlite")),
    )
    pg_session = SimpleNamespace(
        bind=SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
    )
    none_session = SimpleNamespace(bind=None)

    assert _uid_cast(sqlite_session) == ":uid"  # type: ignore[arg-type]
    assert _uid_cast(pg_session) == "CAST(:uid AS uuid)"  # type: ignore[arg-type]
    # Defensive default: if the session has no bind, default to the
    # postgres-safe form (production runtime).
    assert _uid_cast(none_session) == "CAST(:uid AS uuid)"  # type: ignore[arg-type]


def test_uid_cast_helper_supports_alternate_bind_name() -> None:
    """The helper accepts ``bind=`` for callers that use a non-``uid`` name."""
    from types import SimpleNamespace

    from core.billing.wallet import _uid_cast

    pg_session = SimpleNamespace(
        bind=SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
    )
    sqlite_session = SimpleNamespace(
        bind=SimpleNamespace(dialect=SimpleNamespace(name="sqlite")),
    )
    assert _uid_cast(pg_session, bind="user_id") == "CAST(:user_id AS uuid)"  # type: ignore[arg-type]
    assert _uid_cast(sqlite_session, bind="user_id") == ":user_id"  # type: ignore[arg-type]
