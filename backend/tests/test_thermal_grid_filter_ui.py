"""Unchecking a store in the Price Heatmap redraws one heatmap, not two.

The store filter row swapped its response into `closest div[hx-get]`, and
`closest` matches the element itself: the row is a div[hx-get]. A fresh
heatmap (filters + table) landed inside the checkbox row while the old table
stayed below it, so the page showed two heatmaps.

Opt-in (`uv run pytest -m e2e`) because it drives Chromium; no live server.
"""

from datetime import datetime
from pathlib import Path

import pytest
from playwright.sync_api import Route, expect, sync_playwright

from app.models import Item, Receipt, ReceiptItem, Store

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
ORIGIN = "http://trends.test"


@pytest.mark.e2e
def test_unchecking_a_store_keeps_one_heatmap(client, db):
    stores = [Store(name=n) for n in ("Store A", "Store B", "Store C")]
    milk = Item(name="Whole Milk")
    db.add_all([*stores, milk])
    db.flush()
    for store, price in zip(stores, (3.49, 3.99, 4.29), strict=True):
        r = Receipt(
            store_id=store.id, status="completed", purchase_date=datetime.now(), total_amount=price
        )
        db.add(r)
        db.flush()
        db.add(ReceiptItem(receipt_id=r.id, item_id=milk.id, price=price, quantity=1))
    db.commit()

    html = client.get("/trends").text

    def handle(route: Route) -> None:
        url = route.request.url[len(ORIGIN) :]
        path = url.split("?")[0]
        if path.startswith("/static/"):
            route.fulfill(path=str(STATIC_DIR / path[len("/static/") :]))
        elif path == "/trends":
            route.fulfill(content_type="text/html", body=html)
        elif path == "/api/trends/fragment/thermal-grid":
            route.fulfill(content_type="text/html", body=client.get(url).text)
        else:
            # Other charts and fragments: an empty answer keeps the heatmap alone.
            route.fulfill(content_type="text/html", body="")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.route(f"{ORIGIN}/**", handle)
        page.goto(f"{ORIGIN}/trends")
        tables = page.locator("#thermal-grid table")
        expect(tables).to_have_count(1)
        expect(page.locator("#thermal-grid thead th")).to_have_count(5)  # Item, Basis, 3 stores

        filters = page.locator("#thermal-grid-filters")
        filters.get_by_label("Store B").uncheck()

        # Wait for the redraw: Store B's column goes away.
        expect(page.locator("#thermal-grid thead th")).to_have_count(4)
        expect(tables).to_have_count(1)
        expect(filters).to_have_count(1)
        expect(filters.get_by_label("Store B")).not_to_be_checked()
        browser.close()
