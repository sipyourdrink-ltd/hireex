"""SQL helpers used across admin search surfaces (MT-136).

Tiny module: just enough to escape ``LIKE`` / ``ILIKE`` metacharacters
before wrapping them in ``%…%``. Postgres ``LIKE`` treats ``%`` and
``_`` as wildcards; the operator typing ``john_doe@x.com`` should
match only that literal string, not ``johnXdoe@x.com``.

Pair the result with ``ESCAPE '\\'`` on the SQL side so the explicit
escape character is portable (the default differs between vendors).
"""

from __future__ import annotations


def escape_like(s: str) -> str:
    """Escape SQL LIKE / ILIKE metacharacters (``\\``, ``%``, ``_``).

    Args:
        s: User-supplied search needle.

    Returns:
        Escaped string safe to wrap in ``%…%`` before binding to an
        ``ILIKE :pattern ESCAPE '\\'`` clause.
    """
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


__all__ = ["escape_like"]
