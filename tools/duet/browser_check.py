"""Offline handoff checks. Run CHROMIUM=/path/to/chromium python browser_check.py [index.html]."""

import json
import os
import re
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

HTML = Path(sys.argv[1]) if len(sys.argv) == 2 else Path(__file__).with_name("index.html")
CANARY = "PRIVATE_48391"


def card(index, check, work_type):
    return {
        "id": f"{CANARY}-{index}",
        "title": f"<b>{CANARY}</b>",
        "company": CANARY,
        "url": f"https://example.invalid/{CANARY}",
        "location": CANARY,
        "salary_min": "739845.00",
        "source": CANARY,
        "needs_check": check,
        "work_type": work_type,
    }


def brief(*items, **changes):
    return {"schema_version": 1, "scope": "stored_open_jobs", "items": list(items), **changes}


FIRST = card(1, "verify_location", "remote")
SECOND = card(2, "verify_pay", "hybrid")
THIRD = card(3, "verify_work_type", None)
FOURTH = card(4, "review_posting", "onsite")
VALID = brief(FIRST, SECOND, THIRD)


def upload(page, data):
    details = page.locator("#advanced")
    if not details.evaluate("el => el.open"):
        details.locator("summary").click()
    expect(page.locator("#input")).to_be_visible()
    payload = data if isinstance(data, bytes) else json.dumps(data).encode()
    page.locator("#input").set_input_files(
        {
            "name": "example.json",
            "mimeType": "application/json",
            "buffer": payload,
        }
    )


def hidden(page):
    expect(page.locator("#ready")).to_be_hidden()
    expect(page.locator("#copy")).to_be_disabled()
    expect(page.locator("#preview")).to_have_value("")


def private(page):
    surface = page.evaluate("""() => [document.documentElement.outerHTML,
      ...Array.from(document.querySelectorAll("textarea, input, select"), el => el.value),
      ...window.copies, ...window.messages].join("\\n")""")
    assert CANARY not in surface and "739845" not in surface, "raw field in UI, log or clipboard"
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "overflow"


def review(page, lang):
    expect(page.locator("#ready")).to_be_visible()
    expect(page.locator("#error")).to_be_hidden()
    expect(page.locator("#copy")).to_be_enabled()
    expect(page.locator("#lang")).to_have_value(lang)
    assert page.evaluate("document.body.dir === 'rtl'") == (lang == "he")
    field = page.locator("textarea#preview")
    expect(field).to_have_js_property("readOnly", True)
    draft = field.input_value()
    question = page.locator("#question")
    expect(question).to_be_visible()
    pattern = {"en": "[A-Za-z]", "ru": "[А-Яа-я]", "he": "[א-ת]"}[lang]
    assert all(re.search(pattern, s) for s in (question.inner_text(), draft)), "wrong language"
    private(page)
    return draft, question.inner_text()


def observe(page, mode):
    page.add_init_script(
        """window.copies=[]; window.messages=[];
        for (const name of ["log","error","info","warn","debug"]) {
            console[name]=(...args)=>window.messages.push(JSON.stringify(args));
        }
        Object.defineProperty(navigator, "clipboard", {value:
          MODE==="missing" ? undefined : {writeText: async value => {
            window.copies.push(value);
            if(MODE==="denied") throw new Error("simulated denial");
          }}});
    """.replace("MODE", json.dumps(mode))
    )


def luminance(color):
    channels = [int(n) / 255 for n in re.findall(r"\d+", color)[:3]]
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in channels]
    return sum(v * weight for v, weight in zip(linear, (0.2126, 0.7152, 0.0722), strict=True))


def positive(page, touch):
    hidden(page)
    buttons = page.locator("#choices button")
    expect(buttons).to_have_count(4)
    for lang in ("ru", "he", "en"):
        page.select_option("#lang", lang)
        questions = set()
        for button in buttons.all():
            if touch:
                button.tap()
            else:
                button.click()
            expect(button).to_have_attribute("aria-pressed", "true")
            colors = button.evaluate("""el => {
              const style = getComputedStyle(el);
              return [style.color, style.backgroundColor];
            }""")
            dark, light = sorted(luminance(color) for color in colors)
            assert (light + 0.05) / (dark + 0.05) >= 4.5, "selected question label contrast"
            expect(page.locator("#picker")).to_be_hidden()
            expect(page.locator("#input")).to_have_value("")
            draft, question = review(page, lang)
            assert question in draft
            questions.add(question)
            page.locator("#clear").click()
            hidden(page)
            expect(buttons.first).to_be_focused()
        assert len(questions) == 4 and page.evaluate("window.copies") == []
    expect(page.locator('#input[type="file"]')).to_have_count(1)
    upload(page, VALID)
    first = review(page, "en")
    picker = page.locator("select#pick")
    assert picker.locator("option").all_text_contents() == ["1", "2", "3"]
    picker.select_option(index=1)
    second = review(page, "en")
    picker.select_option(index=2)
    third = review(page, "en")
    assert len({first[1], second[1], third[1]}) == 3
    picker.select_option(index=0)
    assert review(page, "en") == first
    for lang in ("ru", "he", "en"):
        page.select_option("#lang", lang)
        draft, _ = review(page, lang)
    assert draft == first[0]
    assert page.evaluate("window.copies") == []
    page.locator("#copy").focus()
    page.keyboard.press("Enter")
    page.wait_for_function("window.copies.length === 1")
    assert page.evaluate("window.copies") == [draft]
    page.locator("#clear").click()
    hidden(page)
    expect(page.locator("#input")).to_have_value("")
    upload(page, brief(FOURTH))
    review(page, "en")
    assert page.evaluate("window.copies") == [draft]


def negative(page):
    invalid = [
        b"{",
        b"null",
        brief(),
        brief(FIRST, scope="unrelated"),
        brief(FIRST, schema_version=2),
        brief(FIRST, schema_version=True),
        brief(FIRST, schema_version="1"),
        brief(FIRST, SECOND, THIRD, FOURTH),
        brief(FIRST, {**SECOND, "work_type": CANARY}),
        brief({**FIRST, "needs_check": CANARY}),
        brief(None),
        json.dumps(VALID).encode().ljust(65537, b" "),
    ]
    for data in invalid:
        upload(page, brief(FIRST))
        review(page, "en")
        upload(page, data)
        expect(page.locator("#error")).to_be_visible()
        hidden(page)
        private(page)
    assert page.evaluate("window.copies") == []
    return len(invalid)


def manual(page):
    upload(page, VALID)
    review(page, "en")
    assert page.evaluate("window.copies") == []
    page.locator("#copy").click()
    page.wait_for_function("""() => {
        const p=document.querySelector("#preview");
        return document.activeElement===p && p.selectionStart===0
          && p.selectionEnd===p.value.length;
    }""")
    private(page)


def main():
    assert HTML.is_file(), "Pass the handoff index.html path"
    url = HTML.resolve().as_uri()
    requests, errors = [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM"))
        for width, mode in ((320, "ok"), (1440, "ok"), (390, "missing"), (390, "denied")):
            touch = width == 320
            context = browser.new_context(
                viewport={"width": width, "height": 844},
                offline=True,
                has_touch=touch,
                is_mobile=touch,
            )
            page = context.new_page()
            page.set_default_timeout(2500)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda req: requests.append(req.url) if req.url != url else None)
            page.route(re.compile("^https?://"), lambda route: route.abort())
            observe(page, mode)
            page.goto(url)
            if mode == "ok":
                positive(page, touch)
                if width == 320:
                    page.reload()
                    bad = negative(page)
            else:
                manual(page)
            assert page.url == url and len(context.pages) == 1
            context.close()
        browser.close()
    assert not requests and not errors, "unexpected network, assets or browser errors"
    print(f"PASS: 4 browser configurations, EN/RU/HE, {bad} invalid files, no extra requests.")


if __name__ == "__main__":
    main()
