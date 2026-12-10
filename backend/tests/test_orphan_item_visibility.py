"""Regression tests for 0-receipt orphaned item visibility in search and nutrition lookup.

Orphaned items (rows in ``items`` with zero ``receipt_items``, e.g. left behind
after renaming a receipt line during re-review) must be hidden from search,
item lists, and USDA FDC nutrition lookup/coverage/review — and automatically
reappear if a newly ingested receipt links to that item again.
"""

from datetime import datetime
from unittest.mock import patch

from app.models import Category, Item, Receipt, ReceiptItem, Store
from app.models.nutrition_suggestion import NutritionSuggestion
from app.services.fdc_service import fdc_service
from app.services.nutrition_enricher import get_enrichable_coverage, get_uncovered_items


def _seed_store_and_receipt(db, store_name: str = "Trader Joe's") -> Receipt:
    store = db.query(Store).filter_by(name=store_name).first()
    if not store:
        store = Store(name=store_name)
        db.add(store)
        db.flush()
    receipt = Receipt(
        store_id=store.id,
        purchase_date=datetime(2026, 12, 1),
        total_amount=5.99,
        status="completed",
    )
    db.add(receipt)
    db.commit()
    db.refresh(receipt)
    return receipt


def test_zero_receipt_item_hidden_from_global_and_items_search(client, db):
    cat = Category(name="Pantry")
    db.add(cat)
    db.flush()

    orphan = Item(
        name="TUNA SOLID WHITE ALBACOR",
        normalized_name="tuna solid white albacor",
        category_id=cat.id,
    )
    active = Item(
        name="Solid White Albacore Tuna in Water",
        normalized_name="solid white albacore tuna in water",
        category_id=cat.id,
    )
    db.add_all([orphan, active])
    db.flush()

    receipt = _seed_store_and_receipt(db)
    db.add(ReceiptItem(receipt_id=receipt.id, item_id=active.id, quantity=1.0, price=1.99))
    db.commit()

    for url in (
        "/api/search?q=tuna",
        "/search?q=tuna",
        "/api/items/search?q=tuna",
        "/api/items/list",
    ):
        resp = client.get(url)
        assert resp.status_code == 200
        assert "Solid White Albacore Tuna in Water" in resp.text
        assert "TUNA SOLID WHITE ALBACOR" not in resp.text, f"orphan leaked into {url}"


def test_zero_receipt_item_reappears_when_added_back_via_receipt_save(client, db):
    cat = Category(name="Pantry")
    db.add(cat)
    db.flush()

    orphan = Item(
        name="TUNA SOLID WHITE ALBACOR",
        normalized_name="tuna solid white albacor",
        category_id=cat.id,
        nutrients=None,
    )
    db.add(orphan)
    db.commit()
    db.refresh(orphan)

    # Hidden while orphaned (0 receipts)
    assert "TUNA SOLID WHITE ALBACOR" not in client.get("/api/search?q=tuna").text
    assert "TUNA SOLID WHITE ALBACOR" not in client.get("/search?q=tuna").text
    assert "TUNA SOLID WHITE ALBACOR" not in client.get("/api/items/search?q=tuna").text
    assert orphan.id not in [it.id for it in get_uncovered_items(db, limit=50)]

    # Ingest a new receipt and save the item name as-is
    receipt = _seed_store_and_receipt(db)
    resp = client.post(
        f"/api/receipts/{receipt.id}/save-reviewed-items",
        json={
            "store_name": "Trader Joe's",
            "purchase_date": "2026-12-01",
            "total_amount": 1.99,
            "items": [
                {
                    "name": "TUNA SOLID WHITE ALBACOR",
                    "base_price": 1.99,
                    "quantity": 1.0,
                    "discounts": [],
                    "fees": [],
                    "final_price": 1.99,
                    "category": "Pantry",
                }
            ],
        },
    )
    assert resp.status_code == 200 and resp.json()["success"]

    # Reused the existing Item row and automatically became visible again
    saved_ri = db.query(ReceiptItem).filter_by(receipt_id=receipt.id).first()
    assert saved_ri is not None and saved_ri.item_id == orphan.id
    assert "TUNA SOLID WHITE ALBACOR" in client.get("/api/search?q=tuna").text
    assert "TUNA SOLID WHITE ALBACOR" in client.get("/search?q=tuna").text
    assert "TUNA SOLID WHITE ALBACOR" in client.get("/api/items/search?q=tuna").text
    assert orphan.id in [it.id for it in get_uncovered_items(db, limit=50)]


def test_zero_receipt_item_excluded_from_nutrition_lookup_coverage_and_review(client, db):
    cat = Category(name="Pantry")
    db.add(cat)
    db.flush()

    active_covered = Item(
        name="Brown Rice",
        normalized_name="brown rice",
        category_id=cat.id,
        nutrients={"carbohydrates_100g": 77.0},
    )
    orphan_uncovered = Item(
        name="TUNA SOLID WHITE ALBACOR",
        normalized_name="tuna solid white albacor",
        category_id=cat.id,
        nutrients=None,
    )
    db.add_all([active_covered, orphan_uncovered])
    db.flush()

    receipt = _seed_store_and_receipt(db)
    db.add(ReceiptItem(receipt_id=receipt.id, item_id=active_covered.id, quantity=1.0, price=3.49))
    db.add(
        NutritionSuggestion(
            item_id=orphan_uncovered.id,
            fdc_id=999999,
            fdc_description="Albacore Tuna, Canned",
            match_score=95.0,
            nutrients={"proteins_100g": 24.0},
            status="pending",
            batch_id="test-batch",
        )
    )
    db.commit()

    # Excluded from background enrichment queue and coverage denominator
    assert get_uncovered_items(db, limit=50) == []
    assert get_enrichable_coverage(db) == 100.0

    # Single-item FDC lookup skips 0-receipt orphan without calling the external API
    with patch.object(fdc_service, "enrich_item_data") as mock_api:
        assert fdc_service.enrich_db_item(db, orphan_uncovered.id) is False
        mock_api.assert_not_called()

    # Excluded from nutrition review page and pending count badge
    assert client.get("/settings/nutrition-review/count").json()["count"] == 0
    assert "TUNA SOLID WHITE ALBACOR" not in client.get("/settings/nutrition-review").text
