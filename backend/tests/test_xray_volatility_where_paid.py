"""The volatility radar's tooltip says where the low and high prices were paid.

Each row carries its cheapest and dearest purchase (price, store, date) and
every store's own low and high, all on the row's one price basis so they read
in the same unit as the row's average.
"""

from __future__ import annotations

import datetime

import pytest

from app.api.xray import receipt_xray_data
from app.models import Category, Item, Receipt, ReceiptItem, Store


def _store(db, name):
    s = Store(name=name)
    db.add(s)
    db.commit()
    return s


def _item(db, name="Bananas"):
    category = Category(name="Produce")
    db.add(category)
    db.commit()
    i = Item(name=name, normalized_name=name.lower(), category_id=category.id)
    db.add(i)
    db.commit()
    return i


def _buy(db, store, item, price, day, *, quantity=1.0, unit=None, weight=None):
    r = Receipt(
        store_id=store.id,
        status="completed",
        purchase_date=datetime.datetime(2026, 3, day),
        total_amount=price * quantity,
    )
    db.add(r)
    db.commit()
    db.add(
        ReceiptItem(
            receipt_id=r.id,
            item_id=item.id,
            quantity=quantity,
            price=price,
            weight=weight,
            unit_type=unit,
        )
    )
    db.commit()


def _row(db, name="Bananas"):
    rows = {r["name"]: r for r in receipt_xray_data(db=db)["price_volatility"]}
    return rows[name]


def test_low_and_high_name_the_store_and_day(db):
    item = _item(db)
    whole, amazon = _store(db, "Whole Foods Market"), _store(db, "Amazon Fresh")
    _buy(db, whole, item, 0.79, 1)
    _buy(db, whole, item, 1.77, 5)
    _buy(db, amazon, item, 0.30, 9)
    _buy(db, amazon, item, 0.55, 12)

    row = _row(db)

    assert row["low"] == {"price": 0.3, "store": "Amazon Fresh", "date": "2026-03-09"}
    assert row["high"] == {"price": 1.77, "store": "Whole Foods Market", "date": "2026-03-05"}


def test_each_store_has_its_own_range_cheapest_first(db):
    item = _item(db)
    whole, amazon, safeway = (
        _store(db, "Whole Foods Market"),
        _store(db, "Amazon Fresh"),
        _store(db, "Safeway"),
    )
    _buy(db, whole, item, 0.79, 1)
    _buy(db, whole, item, 1.77, 5)
    _buy(db, amazon, item, 0.30, 9)
    _buy(db, amazon, item, 0.55, 12)
    _buy(db, safeway, item, 0.62, 14)

    assert _row(db)["stores"] == [
        {"store": "Amazon Fresh", "min": 0.3, "max": 0.55, "count": 2},
        {"store": "Safeway", "min": 0.62, "max": 0.62, "count": 1},
        {"store": "Whole Foods Market", "min": 0.79, "max": 1.77, "count": 2},
    ]


def test_one_store_still_reports_its_low_and_high(db):
    item = _item(db, "Nutritional Yeast")
    rainbow = _store(db, "Rainbow Grocery")
    for price, day in ((31.5, 1), (12.0, 4), (6.03, 8)):
        _buy(db, rainbow, item, price, day, quantity=0.5, weight=0.5, unit="lb")

    row = _row(db, "Nutritional Yeast")

    assert row["low"]["store"] == row["high"]["store"] == "Rainbow Grocery"
    assert row["stores"] == [{"store": "Rainbow Grocery", "min": 6.03, "max": 31.5, "count": 3}]


def test_prices_are_per_unit_not_per_package(db):
    """A 2 lb bag at $4 and a 1 lb bag at $3 are $2/lb and $3/lb, not $4 and $3."""
    item = _item(db, "Carrots")
    store = _store(db, "Safeway")
    _buy(db, store, item, 4.00, 1, weight=2.0, unit="lb")
    _buy(db, store, item, 3.00, 2, weight=1.0, unit="lb")
    _buy(db, store, item, 2.50, 3, weight=1.0, unit="lb")

    row = _row(db, "Carrots")

    assert row["basis"] == "lb"
    assert row["low"]["price"] == pytest.approx(2.0)
    assert row["high"]["price"] == pytest.approx(3.0)
    assert (row["low"]["price"], row["high"]["price"]) == (row["min"], row["max"])


def test_a_tied_low_names_the_most_recent_purchase(db):
    item = _item(db)
    whole, amazon = _store(db, "Whole Foods Market"), _store(db, "Amazon Fresh")
    _buy(db, whole, item, 0.50, 2)
    _buy(db, amazon, item, 0.50, 20)
    _buy(db, whole, item, 0.90, 10)

    assert _row(db)["low"] == {"price": 0.5, "store": "Amazon Fresh", "date": "2026-03-20"}


def test_sub_cent_prices_keep_their_digits(db):
    """Sparkling water at a few cents a fl oz must not round its low and high together."""
    item = _item(db, "Sparkling Water")
    store = _store(db, "Safeway")
    for price, day in ((0.0234, 1), (0.0458, 2), (0.0612, 3)):
        _buy(db, store, item, price, day, unit="fl oz")

    row = _row(db, "Sparkling Water")

    assert row["low"]["price"] == 0.0234
    assert row["high"]["price"] == 0.0612
