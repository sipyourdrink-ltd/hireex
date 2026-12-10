"""Check recipient-scoped CLI exports in offline Chromium. Run as a module from the repo root."""

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import Browser, expect, sync_playwright
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "docs/proof-export/source.example.json"
PRIVATE = "PRIVATE_NOTE_1158"
RECIPIENT = "reviewer@example.invalid"
EXAMPLES = {
    "en": ("Platform Engineer · תשתיות · API", "Pay and location"),
    "ru": ("Инженер платформы · תשתיות · API", "Оплата и локация"),
    "he": ("מהנדסת תשתיות · Платформа · API", "שכר ומיקום"),
}
PAY = "₪40,000–49,000 / месяц · תל אביב"
SCREENS = (
    (320, 690, 1, True), (390, 844, 1, True),
    (320, 450, 2, False), (1280, 900, 1, False),
)


def export_selected(directory: Path, title: str, field_name: str) -> Path:
    directory.mkdir()
    source = json.loads(SOURCE.read_text(encoding="utf-8"))
    source["role"]["title"] = title
    source["fields"]["work-location"].update(name=field_name, value=PAY)
    source["fields"]["notes"]["value"] = PRIVATE
    path = directory / "source.json"
    path.write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")
    command = [
        sys.executable, "-m", "domain.proof_export", "--state", str(directory / "state"),
        "--profile", source["profile_id"],
    ]
    expiry = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    preview = subprocess.run(
        [*command, "preview", str(path), "--recipient", RECIPIENT, "--purpose", "Role review",
         "--expires", expiry, "--field", "work-location", "--field", "work-sample"],
        cwd=ROOT, check=True, capture_output=True,
    )
    receipt = json.loads(preview.stderr)
    for fmt in ("html", "json", "email"):
        target = directory / f"summary.{fmt}"
        subprocess.run(
            [*command, "export", receipt["grant"], str(path), "--format", fmt,
             "--confirm", receipt["digest"], "--output", str(target)],
            cwd=ROOT, check=True, capture_output=True,
        )
        data = target.read_bytes()
        assert f"--- {fmt} ({len(data)} bytes) ---\n".encode() + data in preview.stdout
        assert PAY.encode() in data
        assert PRIVATE.encode() not in data
        assert source["fields"]["attestation"]["summary"].encode() not in data
        assert b"private.invalid" not in data
    return directory / "summary.html"


def check_summary(browser: Browser, locale: str, path: Path) -> None:
    for width, height, scale, touch in SCREENS:
        context = browser.new_context(
            viewport={"width": width, "height": height}, device_scale_factor=scale,
            has_touch=touch, locale=locale, offline=True,
        )
        try:
            page = context.new_page()
            requests: list[str] = []
            page.on("request", lambda req, seen=requests: seen.append(req.url))
            page.goto(path.as_uri())
            title, field_name = EXAMPLES[locale]
            heading = page.get_by_role("heading", level=1, name=title, exact=True)
            expect(heading).to_be_visible()
            direction = heading.evaluate("el => getComputedStyle(el).direction")
            assert direction == ("rtl" if locale == "he" else "ltr")
            row = page.get_by_role("listitem").filter(has_text=PAY)
            expect(row).to_have_count(1)
            copied = row.evaluate("""el => {
                const range = document.createRange();
                range.selectNodeContents(el);
                const selection = window.getSelection();
                selection.removeAllRanges();
                selection.addRange(range);
                return selection.toString();
            }""")
            assert copied == f"{field_name} — {PAY}"
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            for paper in ("A4", "Letter"):
                pdf = PdfReader(BytesIO(page.pdf(format=paper)))
                assert len(pdf.pages) == 1, (locale, width, height, paper)
                printed = pdf.pages[0].extract_text()
                assert RECIPIENT in printed and PRIVATE not in printed
            assert all(url == path.as_uri() for url in requests)
        finally:
            context.close()


def main() -> None:
    with TemporaryDirectory() as temp, sync_playwright() as engine:
        browser = engine.chromium.launch(executable_path=os.getenv("CHROMIUM"))
        try:
            for locale, (title, field_name) in EXAMPLES.items():
                path = export_selected(Path(temp) / locale, title, field_name)
                check_summary(browser, locale, path)
            print(f"12 proof contexts and 24 print checks passed in Chromium {browser.version}")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
