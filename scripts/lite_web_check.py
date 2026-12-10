"""Browser check of the web UI served by a running lite container.

    uv run --no-project --with playwright==1.65.3 python scripts/lite_web_check.py http://127.0.0.1:8080
    # first time only: uv run --no-project --with playwright==1.65.3 playwright install chromium

Called by ``scripts/lite_smoke.sh`` when the image carries the web export.
Loads ``/`` in headless Chromium and fails when:

- any response has status 404 or 5xx (every request the page makes);
- the page logs a console error or throws;
- no API call under ``/api/`` answers 2xx JSON within the timeout, i.e. the
  page rendered without data from the API.

Prints the failing requests (method, path, status) and console errors. The
browser only talks to the address given; nothing else is contacted.
"""

from __future__ import annotations

import asyncio
import sys
from urllib.parse import urlsplit

DATA_TIMEOUT_MS = 20_000


async def check(base: str) -> int:  # noqa: PLR0915 - one linear browser run
    from playwright.async_api import Error, async_playwright

    origin = urlsplit(base)
    bad: list[str] = []
    console_errors: list[str] = []
    api_ok: list[str] = []
    calls: list[str] = []

    def on_response(response: object) -> None:
        url = urlsplit(response.url)  # type: ignore[attr-defined]
        status = response.status  # type: ignore[attr-defined]
        method = response.request.method  # type: ignore[attr-defined]
        line = f"{method} {url.path}{'?' + url.query if url.query else ''} -> {status}"
        if url.netloc == origin.netloc and url.path.startswith("/api/"):
            calls.append(line)
            ctype = (response.headers or {}).get("content-type", "")  # type: ignore[attr-defined]
            if 200 <= status < 300 and "json" in ctype:
                api_ok.append(line)
        elif url.netloc == origin.netloc and not url.path.startswith("/_next/"):
            calls.append(line)
        if status == 404 or status >= 500:
            bad.append(line)

    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch()
        except Error as exc:
            print(f"cannot start Chromium: {exc}", file=sys.stderr)
            print(
                "install it once: uv run --no-project --with playwright==1.65.3 "
                "playwright install chromium",
                file=sys.stderr,
            )
            return 2
        page = await browser.new_page()
        page.on("response", on_response)
        page.on(
            "console",
            lambda msg: (
                console_errors.append(msg.text) if msg.type == "error" else None
            ),
        )
        page.on("pageerror", lambda exc: console_errors.append(f"page error: {exc}"))
        await page.goto(base.rstrip("/") + "/", wait_until="networkidle")
        # Wait for the page to render data from the API.
        waited = 0
        while not api_ok and waited < DATA_TIMEOUT_MS:
            await page.wait_for_timeout(500)
            waited += 500
        await page.wait_for_load_state("networkidle")
        await browser.close()

    print("same-origin requests (non-asset):")
    for line in calls:
        print(f"  {line}")
    failed = False
    if bad:
        failed = True
        print("FAIL: 404/5xx responses:")
        for line in bad:
            print(f"  {line}")
    if console_errors:
        failed = True
        print("FAIL: console errors:")
        for text in console_errors:
            print(f"  {text[:300]}")
    if not api_ok:
        failed = True
        print(
            "FAIL: no /api/ call answered 2xx JSON: the page shows no data from the API"
        )
    if failed:
        return 1
    print(f"PASS: {len(api_ok)} API calls answered JSON, no 404/5xx, no console errors")
    return 0


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: lite_web_check.py <base-url>")
    sys.exit(asyncio.run(check(sys.argv[1])))


if __name__ == "__main__":
    main()
