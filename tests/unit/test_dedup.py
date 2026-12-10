"""Unit tests for ``core.utils.dedup.generate_job_id`` (T-310 / ADR-011).

Covers: determinism, case-insensitivity, whitespace collapsing, NFKC
normalization, and cross-field anti-collision.
"""

from __future__ import annotations

import re

from core.utils.dedup import generate_job_id

_HEX_64 = re.compile(r"^[0-9a-f]{64}$")


def test_shape_is_64_hex_lowercase() -> None:
    h = generate_job_id("Engineer", "Acme", "Berlin")
    assert _HEX_64.fullmatch(h), h


def test_determinism_identical_inputs() -> None:
    a = generate_job_id("Senior AI Engineer", "Acme, Inc.", "Berlin, DE")
    b = generate_job_id("Senior AI Engineer", "Acme, Inc.", "Berlin, DE")
    assert a == b


def test_casefold_title() -> None:
    lower = generate_job_id("Senior AI Engineer", "Acme", "Berlin")
    upper = generate_job_id("SENIOR AI engineer", "ACME", "BERLIN")
    mixed = generate_job_id("sEnIoR aI eNgInEeR", "aCMe", "BerLin")
    assert lower == upper == mixed


def test_whitespace_collapsed_and_stripped() -> None:
    canonical = generate_job_id("Senior AI Engineer", "Acme", "Berlin")
    padded = generate_job_id(
        "  Senior   AI\t\tEngineer  ",
        "\nAcme ",
        "Berlin\t",
    )
    assert canonical == padded


def test_nfkc_compatibility_equivalents_collapse() -> None:
    # Fullwidth latin chars should NFKC-fold into ASCII equivalents.
    ascii_hash = generate_job_id("Engineer", "Acme", "Berlin")
    fullwidth_hash = generate_job_id("Ｅｎｇｉｎｅｅｒ", "Acme", "Berlin")  # noqa: RUF001
    assert ascii_hash == fullwidth_hash


def test_nfkc_ligature_collapses() -> None:
    # The "ﬃ" (U+FB03) ligature NFKC-decomposes into "ffi".
    ligature = generate_job_id("Oﬃce Manager", "Acme", "Berlin")
    plain = generate_job_id("Office Manager", "Acme", "Berlin")
    assert ligature == plain


def test_cross_field_anti_collision() -> None:
    # Moving "engineer" between fields must change the hash — ``|``
    # separator is what protects us.
    a = generate_job_id("engineer", "acme", "berlin")
    b = generate_job_id("", "acme", "engineer berlin")
    c = generate_job_id("engineer acme", "", "berlin")
    assert a != b
    assert a != c
    assert b != c


def test_empty_and_none_safe() -> None:
    # None arguments must not crash; they act as empty strings.
    empty = generate_job_id("", "", "")
    none_ish = generate_job_id(None, None, None)  # type: ignore[arg-type]
    assert empty == none_ish
    assert _HEX_64.fullmatch(empty)


def test_distinct_inputs_produce_distinct_hashes() -> None:
    a = generate_job_id("Senior AI Engineer", "Acme", "Berlin")
    b = generate_job_id("Senior AI Engineer", "Acme", "Munich")
    c = generate_job_id("Senior AI Engineer", "Globex", "Berlin")
    d = generate_job_id("Junior AI Engineer", "Acme", "Berlin")
    assert len({a, b, c, d}) == 4
