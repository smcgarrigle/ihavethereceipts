"""On a phone, Upload & Process is on screen once a photo is picked.

The upload card has crept taller more than once: on a Samsung S25 in Chrome
(360 CSS px wide) the button ended up below the fold, so a photo picked from
the gallery seemed to do nothing. Picking a file used to add a "Selected:" line
above the button too, pushing it down further.

FOLD is the visible height measured from a user's S25 screenshot, with the
browser bars showing. The button must end above it, file picked.

Opt-in (`uv run pytest -m e2e`) because it drives Chromium; no live server.
"""

from pathlib import Path

import pytest
from playwright.sync_api import Route, expect, sync_playwright

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
ORIGIN = "http://receipts.test"
WIDTH = 360
FOLD = 510


@pytest.mark.e2e
def test_upload_button_is_above_the_fold_on_a_phone(client, tmp_path):
    html = client.get("/receipts").text
    assert "Upload &amp; Process" in html or "Upload & Process" in html
    photo = tmp_path / "IMG_20261128_093015_receipt_from_the_store.jpg"
    photo.write_bytes(b"\xff\xd8\xff\xe0" + b"\0" * 64)

    def handle(route: Route) -> None:
        path = route.request.url[len(ORIGIN) :].split("?")[0]
        if path.startswith("/static/"):
            route.fulfill(path=str(STATIC_DIR / path[len("/static/") :]))
        elif path == "/receipts":
            route.fulfill(content_type="text/html", body=html)
        else:
            # Receipt list fragments etc.: an empty answer keeps the card alone.
            route.fulfill(content_type="text/html", body="")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(
            viewport={"width": WIDTH, "height": 780}, is_mobile=True, has_touch=True
        )
        page.route(f"{ORIGIN}/**", handle)
        page.goto(f"{ORIGIN}/receipts")
        page.wait_for_function("window.Alpine !== undefined")
        page.set_input_files("#receipt-file", str(photo))

        button = page.get_by_role("button", name="Upload & Process")
        expect(button).to_be_enabled()
        box = button.bounding_box()
        assert box is not None
        bottom = box["y"] + box["height"]
        assert bottom <= FOLD, f"Upload & Process ends at y={bottom:.0f}, fold is {FOLD}"

        # The picked file is still named somewhere on screen.
        name = page.get_by_text(photo.name)
        assert name.is_visible()
        name_box = name.bounding_box()
        assert name_box and name_box["x"] + name_box["width"] <= WIDTH
        # Nothing scrolls sideways.
        assert page.evaluate("document.documentElement.scrollWidth") <= WIDTH
        browser.close()
