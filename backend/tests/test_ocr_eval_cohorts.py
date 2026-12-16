"""Tests for drift-free paired chronological cohort replay in scripts/ocr_eval.py.

Guards the core invariants of ``--cohorts`` and ``--show-misses``:
1. Zero leakage: aliases/catalog items created while reviewing receipt N MUST
   NOT help score receipt N (even if present in live ``store_item_aliases``),
   and MUST help score receipt N+1.
2. True empty-memory baseline: stored ``ocr_data`` that carries an auto-merged
   ``name`` alongside ``original_ocr_name`` must score empty memory against
   ``original_ocr_name``.
3. Cohort isolation by ``(store, input_type)`` (``image``, ``pdf``, ``paste``).
4. Recurring miss aggregation for ``--show-misses``.
5. Cross-machine upload path fallback for ``--live``.
"""

import importlib.util
import json
from datetime import datetime
from pathlib import Path

import pytest

from app.models import Item, Receipt, ReceiptItem, Store, StoreItemAlias

HARNESS = Path(__file__).resolve().parent.parent / "scripts" / "ocr_eval.py"


@pytest.fixture(scope="module")
def harness():
    spec = importlib.util.spec_from_file_location("ocr_eval_cohorts_under_test", HARNESS)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed_receipt(
    db,
    *,
    store: Store,
    image_path: str | None,
    ai_items: list[dict],
    saved_items: list[tuple[Item, float, float]],
    total: float = 10.0,
) -> Receipt:
    receipt = Receipt(
        store_id=store.id,
        purchase_date=datetime(2026, 7, 1),
        total_amount=total,
        status="completed",
        image_path=image_path,
        ocr_data=json.dumps({"items": ai_items, "total_amount": total}),
    )
    db.add(receipt)
    db.flush()
    for item, price, qty in saved_items:
        db.add(
            ReceiptItem(
                receipt_id=receipt.id,
                item_id=item.id,
                price=price,
                quantity=qty,
                unit_price=price,
            )
        )
    db.commit()
    db.refresh(receipt)
    return receipt


def test_alias_from_receipt_n_cannot_leak_into_receipt_n_but_helps_n_plus_1(harness, db):
    """Critical anti-leakage guard: live store_item_aliases must never leak into receipt N."""
    store = Store(name="Costco")
    db.add(store)
    db.flush()
    spinach = Item(name="Kirkland Organic Spinach", normalized_name="kirkland organic spinach")
    db.add(spinach)
    db.flush()

    # Pre-seed the live store_item_aliases table as it exists in production AFTER
    # reviewing receipt N. Replay must ignore this table and build memory strictly
    # from receipts with id < N.
    db.add(
        StoreItemAlias(
            store_id=store.id,
            text_key="ks org spnch",
            printed_text="KS ORG SPNCH",
            item_id=spinach.id,
            source="review",
        )
    )
    db.commit()

    # Receipt N (first time ever seen): memory is empty -> replay MUST miss.
    _seed_receipt(
        db,
        store=store,
        image_path="/tmp/costco_1.jpg",
        ai_items=[{"name": "KS ORG SPNCH", "final_price": 4.99, "quantity": 1}],
        saved_items=[(spinach, 4.99, 1.0)],
        total=4.99,
    )
    # Receipt N+1 (second time seen): memory from receipt N -> replay MUST hit.
    _seed_receipt(
        db,
        store=store,
        image_path="/tmp/costco_2.jpg",
        ai_items=[{"name": "KS ORG SPNCH", "final_price": 4.99, "quantity": 1}],
        saved_items=[(spinach, 4.99, 1.0)],
        total=4.99,
    )

    report = harness.run_cohort_replay(db, min_receipts=1, window=1)
    assert report["n_receipts_replayed"] == 2
    assert len(report["cohorts"]) == 1
    cohort = report["cohorts"][0]

    # Empty memory misses on BOTH receipts (0% exact, 10.0 edits/10).
    assert cohort["raw"]["exact_rate"] == pytest.approx(0.0)
    assert cohort["raw"]["edits_per_10"] == pytest.approx(10.0)

    # Chronological memory misses on receipt N (early window k=1 -> 0%) and hits on
    # receipt N+1 (recent window k=1 -> 100%), giving 50% overall and +50% lift.
    assert cohort["early"]["exact_rate"] == pytest.approx(0.0)
    assert cohort["early"]["edits_per_10"] == pytest.approx(10.0)
    assert cohort["recent"]["exact_rate"] == pytest.approx(1.0)
    assert cohort["recent"]["edits_per_10"] == pytest.approx(0.0)
    assert cohort["replay"]["exact_rate"] == pytest.approx(0.5)
    assert cohort["lift_exact_rate"] == pytest.approx(0.5)
    assert cohort["lift_edits_per_10"] == pytest.approx(5.0)


def test_empty_memory_uses_original_ocr_name_not_auto_merged_name(harness, db):
    """Auto-merged stored ocr_data must not inflate the empty-memory baseline."""
    store = Store(name="Whole Foods Market")
    db.add(store)
    db.flush()
    buns = Item(name="365 Organic Hamburger Buns", normalized_name="365 organic hamburger buns")
    db.add(buns)
    db.commit()

    _seed_receipt(
        db,
        store=store,
        image_path="/tmp/wf_1.jpg",
        ai_items=[
            {
                "name": "365 Organic Hamburger Buns",
                "original_ocr_name": "365WFM OG HMBRGR BUNS",
                "final_price": 4.99,
                "quantity": 1,
            }
        ],
        saved_items=[(buns, 4.99, 1.0)],
        total=4.99,
    )

    report = harness.run_cohort_replay(db, min_receipts=1)
    cohort = report["cohorts"][0]
    # Because original_ocr_name is used, empty memory must NOT get credit for the
    # auto-merged catalog name.
    assert cohort["raw"]["exact_rate"] == pytest.approx(0.0)
    assert cohort["replay"]["exact_rate"] == pytest.approx(0.0)


def test_cohorts_isolate_store_and_input_type(harness, db):
    """Same store across image, pdf, and paste must form separate cohorts."""
    store = Store(name="Safeway")
    db.add(store)
    db.flush()
    milk = Item(name="Whole Milk", normalized_name="whole milk")
    db.add(milk)
    db.commit()

    for path in ("/tmp/s1.jpg", "/tmp/s2.pdf", None):
        _seed_receipt(
            db,
            store=store,
            image_path=path,
            ai_items=[{"name": "Whole Milk", "final_price": 4.29, "quantity": 1}],
            saved_items=[(milk, 4.29, 1.0)],
            total=4.29,
        )

    report = harness.run_cohort_replay(db, min_receipts=1)
    keys = {(c["store"], c["input_type"]) for c in report["cohorts"]}
    assert keys == {
        ("Safeway", "image"),
        ("Safeway", "pdf"),
        ("Safeway", "paste"),
    }


def test_show_misses_aggregates_recurring_misses(harness, db):
    """Repeated misses are grouped and ranked by count with sample receipt IDs."""
    store = Store(name="Costco")
    db.add(store)
    db.flush()
    croissant = Item(name="Butter Croissants", normalized_name="butter croissants")
    db.add(croissant)
    db.commit()

    # Two distinct unaliased OCR spellings (>1 edit apart) so both remain misses.
    r1 = _seed_receipt(
        db,
        store=store,
        image_path="/tmp/c1.jpg",
        ai_items=[{"name": "BTR CRS", "final_price": 5.99, "quantity": 1}],
        saved_items=[(croissant, 5.99, 1.0)],
        total=5.99,
    )
    r2 = _seed_receipt(
        db,
        store=store,
        image_path="/tmp/c2.jpg",
        ai_items=[{"name": "BUTTER CRSNT", "final_price": 5.99, "quantity": 1}],
        saved_items=[(croissant, 5.99, 1.0)],
        total=5.99,
    )

    report = harness.run_cohort_replay(db, min_receipts=1, top_misses=5)
    misses = report["cohorts"][0]["top_misses"]
    assert len(misses) == 2
    assert all(m["kind"] == "name" and m["truth"] == "Butter Croissants" for m in misses)
    seen_rids = {rid for m in misses for rid in m["receipt_ids"]}
    assert seen_rids == {r1.id, r2.id}


def test_replay_resolves_one_char_jitter_and_expands_crv_fees(harness, db):
    """Replay mirrors receipt_review.js CRV splitting and 1-char store-alias jitter."""
    store = Store(name="Costco")
    db.add(store)
    db.flush()
    water = Item(
        name="Kirkland Sparkling Water 35ct",
        normalized_name="kirkland sparkling water 35ct",
    )
    crv = Item(name="CRV", normalized_name="crv")
    db.add_all([water, crv])
    db.commit()

    # Receipt 1: OCR folds $1.75 CRV into final_price ($13.74 = $11.99 + $1.75).
    _seed_receipt(
        db,
        store=store,
        image_path="/tmp/costco_crv_1.jpg",
        ai_items=[
            {
                "name": "KS SPRKLNG WTR",
                "final_price": 13.74,
                "quantity": 1,
                "fees": [{"amount": 1.75, "type": "crv", "description": "CRV"}],
            }
        ],
        saved_items=[(water, 11.99, 1.0), (crv, 1.75, 1.0)],
        total=13.74,
    )
    # Receipt 2: 1-char thermal typo ("KS SPRKLNG WTA") + embedded CRV fee.
    _seed_receipt(
        db,
        store=store,
        image_path="/tmp/costco_crv_2.jpg",
        ai_items=[
            {
                "name": "KS SPRKLNG WTA",
                "final_price": 13.74,
                "quantity": 1,
                "fees": [{"amount": 1.75, "type": "crv", "description": "CRV"}],
            }
        ],
        saved_items=[(water, 11.99, 1.0), (crv, 1.75, 1.0)],
        total=13.74,
    )

    report = harness.run_cohort_replay(db, min_receipts=1, window=1)
    cohort = report["cohorts"][0]
    # Receipt 2 (recent window k=1): 1-char jitter resolves water AND CRV splits
    # cleanly -> 100% exact match, 0 edits/10!
    assert cohort["recent"]["exact_rate"] == pytest.approx(1.0)
    assert cohort["recent"]["edits_per_10"] == pytest.approx(0.0)


def test_resolve_upload_path_falls_back_to_local_uploads(harness, tmp_path, monkeypatch):
    uploads = tmp_path / "data" / "uploads"
    uploads.mkdir(parents=True)
    local_file = uploads / "abc123.jpg"
    local_file.write_bytes(b"\xff\xd8\xff")

    monkeypatch.chdir(tmp_path)
    resolved = harness.resolve_upload_path("/some/other/machine/data/uploads/abc123.jpg")
    assert resolved == str(local_file)
    assert harness.resolve_upload_path("/nonexistent/missing.jpg") is None
