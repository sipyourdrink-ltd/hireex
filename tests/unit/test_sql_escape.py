"""Unit tests for the SQL LIKE/ILIKE metachar escape helper (MT-136)."""

from __future__ import annotations

import pytest

from core.utils.sql import escape_like


class TestEscapeLike:
    """Cover the four escape cases + an empty string."""

    @pytest.mark.parametrize(
        ("raw", "escaped"),
        [
            # Underscore is the surprising one — operator typing
            # ``john_doe`` wants only literal underscores, not "any char".
            ("john_doe", r"john\_doe"),
            # Percent: literal "100%" should match exactly that.
            ("100%", r"100\%"),
            # Backslash escaping itself — must come first so the new
            # backslashes don't double-escape.
            ("a\\b", "a\\\\b"),
            # Apostrophe is fine — parameterised binding handles it,
            # the helper leaves it alone.
            ("O'Brien", "O'Brien"),
            # Empty input.
            ("", ""),
            # Combo: percent + underscore + backslash.
            (r"x_%\\y", r"x\_\%\\\\y"),
        ],
    )
    def test_escape_metachars(self, raw: str, escaped: str) -> None:
        assert escape_like(raw) == escaped

    def test_round_trip_safe_for_literal_match(self) -> None:
        """An escaped pattern wrapped in ``%…%`` is a literal substring match.

        The point of the helper is that ``ILIKE %john\\_doe%`` matches
        only emails containing the exact substring ``john_doe`` (the
        ``\\_`` collapses to a literal ``_`` under the ESCAPE clause).
        """
        needle = "john_doe@example.com"
        wrapped = f"%{escape_like(needle)}%"
        assert wrapped == r"%john\_doe@example.com%"
