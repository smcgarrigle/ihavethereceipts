"""The Recent Receipts store filter starts collapsed to one row.

With dozens of stores the pills filled six or seven rows above the receipts.
Collapsed (the default on every load) shows the pills that fit on the first
row, then a "+N more" pill on that same row; it expands to all of them, with
"Show less" to collapse again. Few enough stores to fit on one row show no
extra pill at all.

Opt-in (`uv run pytest -m e2e`) because it drives Chromium; no live server.
"""

from datetime import datetime
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, Route, expect, sync_playwright

from app.models import Receipt, Store

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
ORIGIN = "http://receipts.test"
TEN = [
    "Amazon Fresh",
    "Bevmo!",
    "Costco",
    "Daiso",
    "Farmers Market",
    "Grocery Outlet",
    "Rainbow Grocery",
    "Safeway",
    "Trader Joe's",
    "Whole Foods Market",
]


def _page_html(client, db, names: list[str]) -> str:
    for name in names:
        store = Store(name=name)
        db.add(store)
        db.flush()
        db.add(
            Receipt(
                image_path="x.jpg",
                status="completed",
                store_id=store.id,
                total_amount=1,
                purchase_date=datetime(2026, 1, 1),
            )
        )
    db.commit()
    return str(client.get("/receipts").text)


def _open(browser: Browser, html: str, width: int) -> Page:
    page = browser.new_page(viewport={"width": width, "height": 900})

    def handle(route: Route) -> None:
        path = route.request.url[len(ORIGIN) :].split("?")[0]
        if path.startswith("/static/"):
            route.fulfill(path=str(STATIC_DIR / path[len("/static/") :]))
        elif path == "/receipts":
            route.fulfill(content_type="text/html", body=html)
        else:
            route.fulfill(content_type="text/html", body="")

    page.route(f"{ORIGIN}/**", handle)
    page.goto(f"{ORIGIN}/receipts")
    page.wait_for_function("window.Alpine !== undefined")
    _settle(page)
    return page


def _settle(page: Page) -> int:
    """Wait until fonts are in and the visible pill count holds steady; the
    row is re-fitted when a web font finishes loading."""
    page.wait_for_function("document.fonts.status === 'loaded'")
    last, steady = -1, 0
    for _ in range(50):
        count = page.locator("[data-pill]:visible").count()
        steady = steady + 1 if count == last else 0
        if steady >= 3:
            return count
        last = count
        page.wait_for_timeout(100)
    raise AssertionError("pill count never settled")


def _row_tops(page: Page) -> list[int]:
    """offsetTop of every visible pill, the "+N more" pill included."""
    tops: list[int] = page.evaluate(
        "[...document.querySelectorAll('[data-pill], [x-ref=more]')]"
        ".filter(e => e.offsetParent).map(e => e.offsetTop)"
    )
    return tops


@pytest.mark.e2e
@pytest.mark.parametrize("width", [1200, 360])
def test_many_stores_collapse_to_one_row(client, db, width):
    html = _page_html(client, db, TEN)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = _open(browser, html, width)
        pills = page.locator("[data-pill]")
        more = page.locator("button[x-ref=more]")

        expect(more).to_be_visible()
        shown = _settle(page)
        assert 0 < shown < len(TEN)
        assert more.inner_text() == f"+{len(TEN) - shown} more"
        tops = _row_tops(page)
        assert max(tops) - min(tops) < 4, f"collapsed filter spans rows: {tops}"

        more.click()
        expect(pills.last).to_be_visible()
        assert page.locator("[data-pill]:visible").count() == len(TEN)
        expect(more).to_be_hidden()
        less = page.get_by_role("button", name="Show less")
        expect(less).to_be_visible()

        less.click()
        expect(more).to_be_visible()
        assert _settle(page) == shown
        browser.close()


@pytest.mark.e2e
def test_a_hidden_selected_store_is_counted(client, db):
    html = _page_html(client, db, TEN)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = _open(browser, html, 1200)
        page.locator("button[x-ref=more]").click()
        page.get_by_role("button", name="Whole Foods Market").click()
        page.get_by_role("button", name="Show less").click()
        expect(page.locator("button[x-ref=more]")).to_contain_text("(1 selected)")
        browser.close()


@pytest.mark.e2e
def test_few_stores_show_no_more_pill(client, db):
    html = _page_html(client, db, ["Safeway", "Trader Joe's"])
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = _open(browser, html, 1200)
        assert page.locator("[data-pill]:visible").count() == 2
        expect(page.locator("button[x-ref=more]")).to_be_hidden()
        expect(page.get_by_role("button", name="Show less")).to_be_hidden()
        browser.close()
