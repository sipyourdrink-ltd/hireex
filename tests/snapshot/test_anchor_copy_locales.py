"""MT-18 — verbatim anchor-copy guard for the operator-native locale.

The 12 upsell-anchor scenarios in ``web/messages/<lang>/app.json`` ship
the persuasion copy committed in ``pr/marketing/HIREX-MARKET-SELECTION
-GO-TO.md`` §5. Russian is the operator's native language and the most
load-bearing market (Israel RU-aliyah segment); the strings here MUST
match the memo character-for-character.

HE is AI-translated first-pass per memo §4 and reviewed downstream —
it does not block this snapshot.

MT-237 follow-up: ES + PL removed; their anchor-copy assertions are
gone alongside the catalogs.
"""

from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_RU = REPO_ROOT / "web" / "messages" / "ru" / "app.json"


# Verbatim from the MT-18 ticket §"Locale catalog seeds" which reproduces
# memo §5. If the marketing memo is updated, copy the new strings here
# in the same commit that updates `web/messages/ru/app.json`.
EXPECTED_RU_ANCHORS: dict[str, str] = {
    "cap_hit_free_to_plus": (
        "Сегодня посмотрел 20. На Plus каждое утро — 30 при том же усилии."
    ),
    "cap_hit_plus_to_pro": (
        "Список из 30 в день — солидно. Pro снимает потолок, "
        "чтобы не упустить ту самую."
    ),
    "cap_hit_free_to_plus_late": (
        "Та роль, которую ты бы взял, в 21-й строке. Plus покажет её завтра в 06:00."
    ),
    "disabled_field_free_to_plus": "Plus-юзеры выбирают, какие борды сканировать.",
    "disabled_field_plus_to_pro_weights": (
        "Pro-юзеры настраивают веса скоринга — так нишевые роли всплывают."
    ),
    "disabled_field_plus_to_pro_save": (
        "Pro даёт сохранить тот профиль поиска, который наконец сошёлся."
    ),
    "scroll_end_free_to_plus": "Plus-участники уже отфильтровали следующие 30.",
    "scroll_end_plus_to_pro": (
        "Pro-участники читают те 30, которые ты увидишь завтра — уже скоренные глубже."
    ),
    "pro_taster_remaining": (
        "Ты использовал {used} из {total} Pro-проб в этом цикле. Pro снимает лимит."
    ),
    "pro_taster_exhausted": (
        "Pro-пробы сбросятся в твоём следующем биллинговом цикле. "
        "Pro снимает лимит совсем."
    ),
    "post_onboarding_free_to_plus": (
        "Plus запускает поиск дважды в день, чтобы утро начиналось с резкого списка."
    ),
    "post_onboarding_plus_to_pro": (
        "Pro гоняет глубокий агент ночью — большинство юзеров находят "
        "свою роль на первой неделе Pro."
    ),
}


def test_ru_anchors_match_memo_verbatim() -> None:
    """Russian anchors must equal the marketing memo §5 copy verbatim."""
    catalog = json.loads(APP_RU.read_text(encoding="utf-8"))
    anchors = catalog["anchors"]
    for key, expected in EXPECTED_RU_ANCHORS.items():
        actual = anchors.get(key)
        assert actual == expected, (
            f"RU anchor drift on {key!r}:\n"
            f"  expected: {expected!r}\n"
            f"  actual:   {actual!r}"
        )
