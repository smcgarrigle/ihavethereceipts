"""The processing screen prints run warnings in orange.

Opt-in (`uv run pytest -m e2e`) because it drives Chromium, but it needs no
live server: the page is rendered by the in-process TestClient and served to
the browser through route interception, and /api/receipts/{id}/status answers
from a script. Playwright's fake clock skips the animation delays.
"""

import json
from datetime import datetime
from pathlib import Path

import pytest
from playwright.sync_api import Route, sync_playwright

from app.models import Receipt

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
ORIGIN = "http://receipts.test"
ORANGE_400 = "rgb(251, 146, 60)"  # Tailwind text-orange-400

BUSY = "gemini-3.7-flash unavailable for categorization (503 UNAVAILABLE: high demand)."
# Server-supplied text must render as text, never as markup.
HOSTILE = "<img src=x onerror=\"document.body.dataset.pwned='1'\"> unavailable (500)."


@pytest.mark.e2e
def test_run_warnings_print_in_orange(client, db):
    receipt = Receipt(image_path="x.jpg", status="processing", purchase_date=datetime(2026, 1, 1))
    db.add(receipt)
    db.commit()
    html = client.get(f"/receipts/{receipt.id}/review").text
    assert "TERM // GROCERY_OCR" in html

    # Each poll gets the next answer; the last one repeats.
    polls = [
        {"status": "processing", "warnings": [BUSY + " Trying gemini-3.6-flash."]},
        {"status": "processing", "warnings": [BUSY + " Trying gemini-3.6-flash.", HOSTILE]},
        {"status": "completed", "warnings": [BUSY + " Trying gemini-3.6-flash.", HOSTILE]},
    ]
    served = {"n": 0, "pages": 0}

    def handle(route: Route) -> None:
        path = route.request.url[len(ORIGIN) :].split("?")[0]
        if path.startswith("/static/"):
            route.fulfill(path=str(STATIC_DIR / path[len("/static/") :]))
        elif path == f"/api/receipts/{receipt.id}/status":
            body = polls[min(served["n"], len(polls) - 1)]
            served["n"] += 1
            route.fulfill(content_type="application/json", body=json.dumps(body))
        elif path == f"/receipts/{receipt.id}/review":
            served["pages"] += 1
            # The reload after completion would show the review page; a stub
            # is enough to tell that it happened.
            route.fulfill(
                content_type="text/html", body=html if served["pages"] == 1 else "<p>review</p>"
            )
        else:
            route.fulfill(status=404, body="")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.clock.install()
        page.route(f"{ORIGIN}/**", handle)
        page.goto(f"{ORIGIN}/receipts/{receipt.id}/review")

        # Advance in 0.5s steps (polls are every 2s); each fetch reply arrives
        # in real time, so let it land before the next step. Steps shorter
        # than the 1.5s reload delay catch the terminal before it reloads.
        done = (
            "(document.getElementById('term-output')?.innerText ?? '')"
            ".includes('EXTRACTED')"  # scripted lines use &nbsp; between words
        )
        for _ in range(160):
            page.clock.run_for(500)
            page.wait_for_timeout(50)
            if page.evaluate(done):
                break
        assert page.evaluate(done), page.locator("#term-output").inner_text()

        # The newest lines are on screen: the box is overflow-hidden and used
        # to stay at the top, cutting off everything past the first screenful.
        box = page.locator("#term-output").bounding_box()
        last = page.locator("#term-output div").last.bounding_box()
        assert box and last
        assert box["y"] <= last["y"] and last["y"] + last["height"] <= box["y"] + box["height"] + 1

        warn_lines = page.locator("#term-output .text-orange-400")
        assert warn_lines.count() == 2, "each warning printed once, not once per poll"
        assert warn_lines.nth(0).inner_text() == "[WARN] " + BUSY + " Trying gemini-3.6-flash."
        assert warn_lines.nth(1).inner_text() == "[WARN] " + HOSTILE
        assert warn_lines.nth(0).evaluate("el => getComputedStyle(el).color") == ORANGE_400
        assert page.evaluate("document.body.dataset.pwned") is None
        assert page.locator("#term-output img").count() == 0

        # Warnings come before the completion lines, in arrival order.
        text = page.locator("#term-output").inner_text()
        assert text.index(BUSY) < text.index(HOSTILE[:20]) < text.index("EXTRACTED")
        browser.close()


def test_processing_terminal_is_scrollable_and_exposes_csrf_retry(client, db):
    receipt = Receipt(image_path="x.jpg", status="processing", purchase_date=datetime(2026, 1, 1))
    db.add(receipt)
    db.commit()

    html = client.get(f"/receipts/{receipt.id}/review").text
    assert "TERM // GROCERY_OCR" in html
    assert 'id="term-output"' in html
    # #term-output must allow vertical scrolling rather than clipping overflow.
    term_line = next(line for line in html.splitlines() if 'id="term-output"' in line)
    assert "overflow-y-auto" in term_line
    assert "overflow-hidden" not in term_line
    assert 'name="csrf-token"' in html
    assert 'id="retry-ocr-btn"' in html
    assert f'const receiptId = "{receipt.id}";' in html
    assert "'/api/receipts/' + receiptId + '/reprocess'" in html


@pytest.mark.e2e
def test_long_polling_does_not_push_warnings_off_screen_and_retry_posts_csrf(client, db):
    receipt = Receipt(image_path="x.jpg", status="processing", purchase_date=datetime(2026, 1, 1))
    db.add(receipt)
    db.commit()
    html = client.get(f"/receipts/{receipt.id}/review").text

    reprocess_headers: dict[str, str] = {}

    def handle(route: Route) -> None:
        path = route.request.url[len(ORIGIN) :].split("?")[0]
        if path.startswith("/static/"):
            route.fulfill(path=str(STATIC_DIR / path[len("/static/") :]))
        elif path == f"/api/receipts/{receipt.id}/status":
            route.fulfill(
                content_type="application/json",
                body=json.dumps(
                    {"status": "processing", "warnings": [BUSY + " Trying gemini-3.6-flash."]}
                ),
            )
        elif path == f"/api/receipts/{receipt.id}/reprocess":
            reprocess_headers.update(route.request.headers)
            route.fulfill(
                content_type="application/json",
                body=json.dumps({"status": "processing", "receipt_id": receipt.id}),
            )
        elif path == f"/receipts/{receipt.id}/review":
            route.fulfill(content_type="text/html", body=html)
        else:
            route.fulfill(status=404, body="")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.clock.install()
        page.route(f"{ORIGIN}/**", handle)
        page.goto(f"{ORIGIN}/receipts/{receipt.id}/review")

        # Run past boot + 250+ polls (>8 minutes of simulated waiting). Previously
        # this flooded #term-output with 250+ hex tokens and pushed warnings off screen.
        for _ in range(520):
            page.clock.run_for(1000)
            page.wait_for_timeout(5)

        box = page.locator("#term-output").bounding_box()
        warn_box = page.locator("#term-output .text-orange-400").first.bounding_box()
        assert box and warn_box
        assert warn_box["y"] >= box["y"] - 1, (
            "hex polling pushed the warning off the top of the box"
        )
        assert "[WAIT " in page.locator("#poll-activity").inner_text()

        retry_btn = page.locator("#retry-ocr-btn")
        assert retry_btn.is_visible()
        retry_btn.click()
        page.wait_for_timeout(50)
        assert "x-csrf-token" in reprocess_headers
        browser.close()
