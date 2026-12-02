"""MT-18 — locale catalog completeness drift guard.

The English catalog under ``web/messages/en/*.json`` is the master.
Every key that exists in English MUST exist in the other shipped
locales (``ru`` / ``he``). This test fails the build the moment a
developer adds a key but forgets the catalog update.

We compare the *flattened key path* (e.g. ``app.account.title``) so a
missing nested object surfaces clearly. Values are not compared —
translation drift is expected and intentional.

MT-237 follow-up: ES/PL fully removed; the on-disk catalogs are gone
and the supported set is EN+RU+HE only. Re-introducing a locale is a
fresh translation pass + the matching ``web/messages/<lang>/*.json``
commit, NOT a flag flip.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
MESSAGES_ROOT = REPO_ROOT / "web" / "messages"

LOCALES = ("en", "ru", "he")
NAMESPACES = ("app", "marketing", "email", "admin")


def _flatten(obj: Any, prefix: str = "") -> set[str]:
    """Walk a nested dict/list and emit dotted key paths."""
    out: set[str] = set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(value, dict):
                out.update(_flatten(value, path))
            else:
                out.add(path)
    return out


def _load(locale: str, namespace: str) -> dict[str, Any]:
    path = MESSAGES_ROOT / locale / f"{namespace}.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("namespace", NAMESPACES)
@pytest.mark.parametrize("locale", [loc for loc in LOCALES if loc != "en"])
def test_locale_has_every_english_key(locale: str, namespace: str) -> None:
    """Every key in ``en/<ns>.json`` must exist in ``<locale>/<ns>.json``."""
    en_keys = _flatten(_load("en", namespace))
    other_keys = _flatten(_load(locale, namespace))
    missing = en_keys - other_keys
    assert not missing, (
        f"Locale {locale!r} is missing {len(missing)} key(s) from "
        f"namespace {namespace!r}: {sorted(missing)[:10]}"
    )


def test_namespace_files_exist_for_every_locale() -> None:
    """Catch the silent miss: a locale folder without one of the files."""
    for locale in LOCALES:
        for ns in NAMESPACES:
            assert (MESSAGES_ROOT / locale / f"{ns}.json").is_file(), (
                f"Missing catalog: web/messages/{locale}/{ns}.json"
            )


# ---------------------------------------------------------------------------
# MT-237 follow-up — ES/PL fully removed
# ---------------------------------------------------------------------------


CONFIG_TS = REPO_ROOT / "web" / "src" / "i18n" / "config.ts"


def test_locales_is_en_ru_he_only() -> None:
    """``LOCALES`` is exactly EN+RU+HE; ES/PL fully removed (MT-237).

    Eleven open i18n drift bugs (MT-164..MT-178) traced back to ES/PL
    fall-out with zero paying users in either locale. The earlier
    ``HIREEX_I18N_EXPANDED`` flag shipped them disabled by default;
    this follow-up deletes the on-disk catalogs and locks the typed
    LOCALES tuple to the three shipped languages.
    """
    text = CONFIG_TS.read_text(encoding="utf-8")
    assert '["en", "ru", "he"] as const' in text, (
        "config.ts LOCALES must be the EN+RU+HE tuple post-MT-237. Found:\n" + text
    )
    # The feature flag and the disabled-locale superset MUST be gone —
    # leaving them around regrows the dead-code surface this ticket
    # closed.
    assert "HIREEX_I18N_EXPANDED" not in text, (
        "config.ts must NOT mention HIREEX_I18N_EXPANDED post-MT-237 "
        "follow-up — the flag is removed alongside ES/PL."
    )
    assert "ALL_KNOWN_LOCALES" not in text, (
        "config.ts must NOT export ALL_KNOWN_LOCALES post-MT-237 "
        "follow-up — there is no on-disk superset anymore."
    )


def test_es_pl_catalogs_are_gone() -> None:
    """ES/PL message directories MUST NOT exist on disk (MT-237 follow-up)."""
    for locale in ("es", "pl"):
        path = MESSAGES_ROOT / locale
        assert not path.exists(), (
            f"web/messages/{locale}/ still exists — MT-237 follow-up "
            "removed ES/PL fully. Re-introducing a locale is a fresh "
            "translation pass, not a directory revival."
        )
