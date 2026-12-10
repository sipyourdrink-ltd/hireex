"""MT-914 — guard against SQLAlchemy bind-param / Postgres cast collisions.

The pattern ``:<name>::<type>`` inside ``sa.text(...)`` is ambiguous:
SQLAlchemy's bind-param parser may swallow the ``::`` type-cast sigil as
part of the bind name, producing a server-side "bind parameter does not
exist" failure on every ``alembic upgrade head``.

The canonical fix is ``CAST(:name AS type)`` — used consistently across
the rest of the codebase (wallet, scoring, admin routes).  This test
fails the build if any new migration re-introduces the collision.
"""

from __future__ import annotations

import pathlib
import re

MIGRATIONS_DIR = (
    pathlib.Path(__file__).parents[2]
    / "core"
    / "db"
    / "migrations"
    / "versions"
)

_COLLISION_PATTERN = re.compile(r":[a-z_][a-z0-9_]*::")


def test_no_bind_param_cast_collision_in_migrations() -> None:
    """Fail if any migration file contains ``:<name>::`` (SA bind-param / PG cast clash)."""
    offenders: list[str] = []
    for path in sorted(MIGRATIONS_DIR.glob("*.py")):
        for lineno, line in enumerate(path.read_text().splitlines(), start=1):
            if _COLLISION_PATTERN.search(line):
                offenders.append(f"{path.name}:{lineno}: {line.strip()}")

    assert not offenders, (
        "Bind-param / Postgres cast collision detected in migration(s).\n"
        "Replace `:<name>::<type>` with `CAST(:<name> AS <type>)` in:\n"
        + "\n".join(f"  {o}" for o in offenders)
    )
