"""Ultra-admin allowlist matcher (MT-19).

The allowlist is owned by env (``HIREEX_ADMIN__ULTRA_ADMINS`` in prod,
defaulted in :class:`core.config.AdminSettings`). The DB column
``users.is_ultra_admin`` is a *mirror* — promoted on first login when
the email matches — but every authoritative check goes through this
module so a row toggle alone can never flip the gate.
"""

from __future__ import annotations

from collections.abc import Iterable


def is_ultra_admin_email(email: str | None, allowlist: Iterable[str]) -> bool:
    """Return ``True`` if ``email`` is a case-insensitive allowlist member.

    Args:
        email: Inbound email (or ``None`` from a token without claim).
        allowlist: ``Settings.admin.ultra_admins`` — typically two
            entries, but tolerate any list length.

    Returns:
        ``True`` when the lower-cased ``email`` matches a lower-cased
        allowlist entry. ``False`` for empty / ``None`` input.
    """
    if not email:
        return False
    needle = email.strip().lower()
    if not needle:
        return False
    for entry in allowlist:
        if not entry:
            continue
        if entry.strip().lower() == needle:
            return True
    return False
