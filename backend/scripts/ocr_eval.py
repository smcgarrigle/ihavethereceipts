"""OCR evaluation harness — measure extraction accuracy against human-approved receipts.

Every reviewed receipt in the database is a labeled example: the saved
ReceiptItems are ground truth, and ocr_data holds the AI's original answer.

Modes:
  --stored (default)  Score the stored ocr_data against the approved items.
                      Zero API calls — instant accuracy baseline.
  --live              Re-run OCR on the receipt image with the CURRENT
                      backend/prompt and score that instead. Costs API/GPU
                      time; the OCR cache is keyed on image+prompt (not the
                      model), so move data/ocr_cache aside between models.

Corrections block (--live only):
  --corrections global  (default) the block a first-pass upload gets: the
                        receipt starts as Unknown Store, so all stores
  --corrections store   the block reprocessing gets, scoped to the saved store
  --corrections none    base prompt only, as --live sent before
  A receipt's own corrections are always left out of its block, or the model
  would be handed the answers it is being scored on.

Usage:
  uv run python scripts/ocr_eval.py                     # baseline, 15 receipts
  uv run python scripts/ocr_eval.py --receipt-ids 12 87 310
  uv run python scripts/ocr_eval.py --live --receipt-ids 12 87 310 --json out.json
  uv run python scripts/ocr_eval.py --live --corrections none --limit 5
  uv run python scripts/ocr_eval.py --cohorts           # paired memory replay by store x format
  uv run python scripts/ocr_eval.py --cohorts --store Costco --show-misses

--limit defaults to the number of --receipt-ids when ids are given, else 15.

Metrics per receipt:
  item_recall     labeled items the AI found (fuzzy name pairing)
  item_precision  AI items that correspond to a real labeled item
  name_score      mean name similarity across paired items (0-100), scored on
                  what the model read (original_ocr_name when auto-merge
                  renamed the line), so stored and live runs compare fairly
  price_acc       paired items whose final price matches within $0.01
  total_ok        receipt total within $0.05 of approved total
"""

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path
from statistics import mean
from typing import Any

sys.path.append(os.getcwd())

from rapidfuzz import fuzz

PAIR_THRESHOLD = 55
DEFAULT_LIMIT = 15
DEFAULT_MIN_RECEIPTS = 5
DEFAULT_COHORT_WINDOW = 10
DEFAULT_TOP_MISSES = 15
REPLAY_FUZZY_THRESHOLD = 90
CORRECTION_MODES = ("global", "store", "none")
METRICS = ("item_recall", "item_precision", "name_score", "price_acc", "total_ok")

Extractor = Callable[[str, str], dict]


def ai_name(ai: dict) -> str:
    """The name the model actually read.

    Stored ocr_data is saved after auto-merge renames a line to its catalog name,
    keeping the model's own read in ``original_ocr_name``. Scoring the catalog
    name would credit the stored run with a rename a live run never gets.
    """
    return (ai.get("original_ocr_name") or ai.get("name") or "").strip()


def pair_items(ai_items: list[dict], truth: list[tuple[str, float, float]]):
    """Greedy fuzzy pairing of AI lines to (name, price, qty) ground truth."""
    remaining = list(range(len(truth)))
    pairs, unmatched_ai = [], []
    for ai in ai_items:
        name = ai_name(ai)
        if not name:
            continue
        best_score, best_idx = 0.0, None
        for idx in remaining:
            score = fuzz.token_set_ratio(name.lower(), truth[idx][0].lower())
            ai_price = ai.get("final_price")
            if ai_price is not None and abs(ai_price - truth[idx][1]) < 0.01:
                score += 15
            if score > best_score:
                best_score, best_idx = score, idx
        if best_idx is not None and best_score >= PAIR_THRESHOLD:
            pairs.append((ai, truth[best_idx]))
            remaining.remove(best_idx)
        else:
            unmatched_ai.append(ai)
    return pairs, unmatched_ai, [truth[i] for i in remaining]


def score_receipt(ai_data: dict, receipt) -> dict | None:
    truth = [
        (ri.item.name, round(ri.price * ri.quantity, 2), ri.quantity)
        for ri in receipt.items
        if ri.item
    ]
    ai_items = ai_data.get("items") or []
    if not truth or not ai_items:
        return None

    pairs, unmatched_ai, missed = pair_items(ai_items, truth)
    name_scores = [fuzz.ratio(ai_name(ai).lower(), t[0].lower()) for ai, t in pairs]
    price_hits = [
        1 if ai.get("final_price") is not None and abs(ai["final_price"] - t[1]) < 0.01 else 0
        for ai, t in pairs
    ]
    ai_total = ai_data.get("total_amount")
    return {
        "receipt_id": receipt.id,
        "store": receipt.store.name if receipt.store else "?",
        "n_truth": len(truth),
        "n_ai": len(ai_items),
        "item_recall": len(pairs) / len(truth),
        "item_precision": len(pairs) / len(ai_items) if ai_items else 0.0,
        "name_score": mean(name_scores) if name_scores else 0.0,
        "price_acc": mean(price_hits) if price_hits else 0.0,
        "total_ok": (
            1
            if ai_total is not None
            and receipt.total_amount is not None
            and abs(ai_total - receipt.total_amount) <= 0.05
            else 0
        ),
    }


def resolve_limit(limit: int | None, receipt_ids: list[int] | None) -> int:
    """An explicit --limit wins; otherwise every requested id, or the default."""
    if limit is not None:
        return limit
    return len(receipt_ids) if receipt_ids else DEFAULT_LIMIT


def build_prompt_extra(db, receipt, corrections: str) -> str:
    """The corrections block production would send for this receipt.

    ``global`` matches a first-pass upload, ``store`` matches reprocessing, and
    ``none`` sends the base prompt alone. Corrections come from the same input
    type as the receipt (image, PDF or paste), as in production, and the
    receipt's own corrections are always excluded.
    """
    if corrections == "none":
        return ""
    from app.services.correction_service import get_correction_prompt, input_type_of

    store_name = receipt.store.name if (corrections == "store" and receipt.store) else None
    return get_correction_prompt(
        db,
        store_name,
        exclude_receipt_ids=[receipt.id],
        input_type=input_type_of(receipt.image_path),
    )


def resolve_upload_path(path: str | None) -> str | None:
    """Resolve a receipt upload path, falling back to local data/uploads/<basename>.

    Lets a grocery.db copied from Linux to macOS (or another checkout) run --live
    against local uploads without rewriting absolute paths in the database.
    """
    if not path:
        return None
    if os.path.exists(path):
        return path
    basename = os.path.basename(path)
    if not basename:
        return None
    repo_root = Path(__file__).resolve().parent.parent.parent
    for candidate in (
        repo_root / "data" / "uploads" / basename,
        Path.cwd() / "data" / "uploads" / basename,
        Path.cwd().parent / "data" / "uploads" / basename,
    ):
        if candidate.exists():
            return str(candidate)
    return None


def _production_extract(path: str, prompt_extra: str) -> dict:
    from app.services.ocr import process_pdf_receipt, process_receipt_image

    if path.lower().endswith(".pdf"):
        return process_pdf_receipt(path, prompt_extra)
    return process_receipt_image(path, prompt_extra)


def run_eval(
    db,
    *,
    receipt_ids: list[int] | None,
    limit: int,
    live: bool,
    corrections: str = "global",
    extract: Extractor | None = None,
) -> dict[str, Any]:
    """Score receipts; returns rows plus the receipts that could not be scored."""
    from app.models import Receipt

    extract = extract or _production_extract
    query = (
        db.query(Receipt)
        .filter(
            Receipt.status == "completed",
            Receipt.ocr_data.is_not(None),
            Receipt.image_path.is_not(None),
        )
        .order_by(Receipt.id.desc())
    )
    if receipt_ids:
        query = query.filter(Receipt.id.in_(receipt_ids))
    candidates = query.limit(limit * 3).all()

    rows: list[dict] = []
    errors: list[dict] = []
    unscored: list[int] = []
    for receipt in candidates:
        if len(rows) >= limit:
            break
        try:
            ai_data = json.loads(receipt.ocr_data)
        except (json.JSONDecodeError, TypeError):
            continue
        if ai_data.get("produce_mode") or (receipt.notes == "DEMO_DATA"):
            continue

        if live:
            path = resolve_upload_path(receipt.image_path)
            if not path:
                continue
            ai_data = extract(path, build_prompt_extra(db, receipt, corrections))
            if ai_data.get("error"):
                errors.append({"receipt_id": receipt.id, "error": str(ai_data["error"])})
                continue

        scored = score_receipt(ai_data, receipt)
        if scored:
            rows.append(scored)
        else:
            unscored.append(receipt.id)

    return {"rows": rows, "ocr_errors": errors, "unscored": unscored}


def _is_crv_label(text: str | None) -> bool:
    upper = (text or "").upper()
    return "CRV" in upper or "CA REDEMP" in upper or "REDEMPTION VALUE" in upper


def _expand_crv_fees(ai_items: list[dict]) -> list[dict]:
    """Mirror receipt_review.js: split embedded CRV fees out into standalone CRV lines.

    On load, ``receipt_review.js`` moves each CRV fee out of ``item.fees`` into
    its own CRV row and subtracts the fee from ``item.final_price``. Without this
    step, replay penalizes Costco with fake missed-CRV and price-mismatch edits
    that the review UI already resolves automatically.
    """
    expanded: list[dict] = []
    crv_rows: list[dict] = []
    for ai in ai_items:
        item = dict(ai)
        fees = item.get("fees") or []
        fp = item.get("final_price")
        if fp is None:
            fp = item.get("base_price")
        fp_num = float(fp) if fp is not None else None
        kept_fees = []
        for fee in fees:
            if not isinstance(fee, dict):
                kept_fees.append(fee)
                continue
            fee_type = str(fee.get("type") or "").lower()
            fee_desc = str(fee.get("description") or "")
            if fee_type == "crv" or _is_crv_label(fee_desc):
                amt = float(fee.get("amount") or 0.0)
                if amt > 0:
                    crv_rows.append(
                        {
                            "name": fee_desc or "CRV",
                            "final_price": round(amt, 2),
                            "quantity": 1,
                        }
                    )
                    if fp_num is not None:
                        fp_num = round(fp_num - amt, 2)
            else:
                kept_fees.append(fee)
        if fp_num is not None:
            item["final_price"] = fp_num
        item["fees"] = kept_fees
        expanded.append(item)
    return expanded + crv_rows


def _replay_match_name(
    raw_name: str,
    store_id: int | None,
    aliases_by_store: dict[int, dict[str, Any]],
    catalog_list: list[Any],
    store_item_ids: set[int] | None,
    fuzzy_threshold: int,
    db: Any,
) -> str:
    """Resolve what the review UI would show for ``raw_name`` using ONLY id < N memory."""
    from app.services.item_matcher import get_best_match
    from app.services.store_names import find_jitter_match, text_key

    key = text_key(raw_name)
    if store_id and key:
        store_aliases = aliases_by_store.get(store_id, {})
        aliased = store_aliases.get(key)
        if aliased is not None:
            return str(aliased.name)
        jitter = find_jitter_match(key, store_aliases)
        if jitter is not None:
            return str(jitter.name)
    if catalog_list:
        matched = get_best_match(
            raw_name,
            db,
            threshold=fuzzy_threshold,
            existing_items=catalog_list,
            store_item_ids=store_item_ids,
        )
        if matched is not None:
            return str(matched.name)
    return raw_name


def _score_replay_pass(
    ai_items: list[dict],
    truth: list[tuple[str, float, float]],
    *,
    repeat_keys: set[str],
    record_misses: bool = False,
    receipt_id: int = 0,
) -> dict[str, Any]:
    """Score one pass (raw empty-memory OR chronological replay) on a single receipt."""
    from app.services.store_names import text_key

    pairs, unmatched_ai, missed_truth = pair_items(ai_items, truth)
    n_truth = len(truth)
    exact_name_hits = 0
    price_hits = 0
    edits = 0
    repeat_truth = sum(1 for t in truth if text_key(t[0]) in repeat_keys)
    repeat_exact_hits = 0
    misses: list[dict[str, Any]] = []

    for ai, t in pairs:
        pred_name = ai_name(ai)
        truth_name, truth_price, _qty = t
        name_ok = text_key(pred_name) == text_key(truth_name)
        ai_price = ai.get("final_price")
        price_ok = ai_price is not None and abs(float(ai_price) - truth_price) < 0.01
        if name_ok:
            exact_name_hits += 1
            if text_key(truth_name) in repeat_keys:
                repeat_exact_hits += 1
        if price_ok:
            price_hits += 1
        if not (name_ok and price_ok):
            edits += 1
        if record_misses:
            raw_orig = str(ai.get("_raw_name") or pred_name)
            if not name_ok:
                misses.append(
                    {
                        "kind": "name",
                        "raw": raw_orig,
                        "resolved": pred_name,
                        "truth": truth_name,
                        "receipt_id": receipt_id,
                    }
                )
            elif not price_ok:
                misses.append(
                    {
                        "kind": "price",
                        "raw": raw_orig,
                        "resolved": f"{float(ai_price):.2f}" if ai_price is not None else "None",
                        "truth": f"{truth_price:.2f} ({truth_name})",
                        "receipt_id": receipt_id,
                    }
                )

    edits += len(missed_truth) + len(unmatched_ai)
    if record_misses:
        for t in missed_truth:
            misses.append(
                {
                    "kind": "missed",
                    "raw": "",
                    "resolved": "",
                    "truth": t[0],
                    "receipt_id": receipt_id,
                }
            )
        for ai in unmatched_ai:
            raw_orig = str(ai.get("_raw_name") or ai_name(ai))
            misses.append(
                {
                    "kind": "extra",
                    "raw": raw_orig,
                    "resolved": ai_name(ai),
                    "truth": "",
                    "receipt_id": receipt_id,
                }
            )

    return {
        "n_truth": n_truth,
        "n_paired": len(pairs),
        "exact_name_hits": exact_name_hits,
        "exact_name_rate": exact_name_hits / n_truth if n_truth else 0.0,
        "price_hits": price_hits,
        "price_acc": price_hits / len(pairs) if pairs else 0.0,
        "edits": edits,
        "edits_per_10": (edits / n_truth) * 10.0 if n_truth else 0.0,
        "repeat_truth": repeat_truth,
        "repeat_exact_hits": repeat_exact_hits,
        "misses": misses,
    }


def _aggregate_window(rows: list[dict[str, Any]], key: str) -> dict[str, Any]:
    """Item-weighted aggregation over a slice of receipt replay rows."""
    n_truth = sum(r["n_truth"] for r in rows)
    exact = sum(r[key]["exact_name_hits"] for r in rows)
    edits = sum(r[key]["edits"] for r in rows)
    rep_truth = sum(r[key]["repeat_truth"] for r in rows)
    rep_exact = sum(r[key]["repeat_exact_hits"] for r in rows)
    return {
        "n_receipts": len(rows),
        "first_id": rows[0]["receipt_id"] if rows else None,
        "last_id": rows[-1]["receipt_id"] if rows else None,
        "n_truth": n_truth,
        "exact_rate": exact / n_truth if n_truth else 0.0,
        "edits_per_10": (edits / n_truth) * 10.0 if n_truth else 0.0,
        "repeat_truth": rep_truth,
        "repeat_exact_rate": rep_exact / rep_truth if rep_truth else None,
    }


def _summarize_misses(misses: list[dict[str, Any]], top_n: int) -> list[dict[str, Any]]:
    """Group recurring misses by (kind, raw, resolved, truth) sorted by frequency."""
    counts: Counter[tuple[str, str, str, str]] = Counter()
    rids: dict[tuple[str, str, str, str], list[int]] = defaultdict(list)
    for m in misses:
        sig = (m["kind"], m["raw"], m["resolved"], m["truth"])
        counts[sig] += 1
        if m["receipt_id"] not in rids[sig]:
            rids[sig].append(m["receipt_id"])
    top: list[dict[str, Any]] = []
    for (kind, raw, resolved, truth), count in counts.most_common(top_n):
        top.append(
            {
                "count": count,
                "kind": kind,
                "raw": raw,
                "resolved": resolved,
                "truth": truth,
                "receipt_ids": rids[(kind, raw, resolved, truth)][:5],
            }
        )
    return top


def run_cohort_replay(
    db,
    *,
    store_filter: str | None = None,
    min_receipts: int = DEFAULT_MIN_RECEIPTS,
    window: int = DEFAULT_COHORT_WINDOW,
    fuzzy_threshold: int = REPLAY_FUZZY_THRESHOLD,
    top_misses: int = DEFAULT_TOP_MISSES,
) -> dict[str, Any]:
    """Chronological paired replay of stored receipts (strictly id < N memory).

    Scores every receipt twice on the exact same stored model read
    (``original_ocr_name`` when auto-merge overwrote ``name``):
      1. Empty memory (raw model output, no aliases, no catalog fuzzy match)
      2. Chronological memory (strictly ``id < N`` aliases + catalog)

    The live ``store_item_aliases`` and ``items`` tables are NEVER read for
    matching, guaranteeing zero future leakage.
    """
    from sqlalchemy.orm import joinedload

    from app.models import Item, Receipt, ReceiptItem
    from app.services.correction_service import input_type_of
    from app.services.item_matcher import normalize_item_name
    from app.services.store_names import text_key

    receipts = (
        db.query(Receipt)
        .options(
            joinedload(Receipt.store),
            joinedload(Receipt.items).joinedload(ReceiptItem.item),
        )
        .filter(
            Receipt.status == "completed",
            Receipt.ocr_data.is_not(None),
        )
        .order_by(Receipt.id.asc())
        .all()
    )

    # Strictly chronological in-memory state — updated ONLY AFTER scoring receipt N.
    aliases_by_store: dict[int, dict[str, Item]] = defaultdict(dict)
    catalog_by_id: dict[int, Item] = {}
    store_item_ids: dict[int, set[int]] = defaultdict(set)
    store_item_keys: dict[int, set[str]] = defaultdict(set)

    all_rows: list[dict[str, Any]] = []
    cohort_rows: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

    for receipt in receipts:
        try:
            ai_data = json.loads(receipt.ocr_data)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(ai_data, dict):
            continue
        if ai_data.get("produce_mode") or (receipt.notes == "DEMO_DATA"):
            continue

        ai_items = _expand_crv_fees(ai_data.get("items") or [])
        saved_items = [ri for ri in receipt.items if ri.item is not None]
        if not ai_items or not saved_items:
            continue

        store_id = receipt.store_id
        store_name = receipt.store.name if receipt.store else "Unknown"
        fmt = input_type_of(receipt.image_path)
        truth = [
            (ri.item.name, round(ri.price * ri.quantity, 2), ri.quantity) for ri in saved_items
        ]
        repeat_keys = set(store_item_keys.get(store_id, set())) if store_id else set()

        # --- Pass 1: Empty memory (strictly raw model output) ---
        raw_pass_items = [
            {
                "name": ai_name(ai),
                "final_price": ai.get("final_price"),
                "quantity": ai.get("quantity"),
            }
            for ai in ai_items
        ]
        raw_metrics = _score_replay_pass(raw_pass_items, truth, repeat_keys=repeat_keys)

        # --- Pass 2: Chronological memory (strictly id < N) ---
        catalog_list = list(catalog_by_id.values())
        store_ids_so_far = store_item_ids.get(store_id) if store_id else None
        replay_pass_items = []
        for ai in ai_items:
            raw_name = ai_name(ai)
            resolved_name = (
                _replay_match_name(
                    raw_name,
                    store_id,
                    aliases_by_store,
                    catalog_list,
                    store_ids_so_far,
                    fuzzy_threshold,
                    db,
                )
                if raw_name
                else ""
            )
            replay_pass_items.append(
                {
                    "name": resolved_name,
                    "_raw_name": raw_name,
                    "final_price": ai.get("final_price"),
                    "quantity": ai.get("quantity"),
                }
            )
        replay_metrics = _score_replay_pass(
            replay_pass_items,
            truth,
            repeat_keys=repeat_keys,
            record_misses=True,
            receipt_id=receipt.id,
        )

        row = {
            "receipt_id": receipt.id,
            "store": store_name,
            "input_type": fmt,
            "n_truth": len(truth),
            "n_ai": len(ai_items),
            "raw": raw_metrics,
            "replay": replay_metrics,
        }
        all_rows.append(row)
        cohort_rows[(store_name, fmt)].append(row)

        # --- Commit receipt N into chronological memory AFTER scoring ---
        for ri in saved_items:
            item_obj = ri.item
            if item_obj.id not in catalog_by_id:
                catalog_by_id[item_obj.id] = Item(
                    id=item_obj.id,
                    name=item_obj.name,
                    normalized_name=normalize_item_name(item_obj.name),
                )
            else:
                catalog_by_id[item_obj.id].name = item_obj.name
                catalog_by_id[item_obj.id].normalized_name = normalize_item_name(item_obj.name)
            if store_id:
                store_item_ids[store_id].add(item_obj.id)
                store_item_keys[store_id].add(text_key(item_obj.name))

        if store_id:
            # Mirror store_names.remember_receipt: use correction_service.pair_receipt_lines
            # (which pairs by price as well as name) so heavily abbreviated store lines
            # like Costco's "ATH NA VTY" are aliased just like in production.
            from types import SimpleNamespace

            from app.services.correction_service import pair_receipt_lines

            saved_ns = [
                SimpleNamespace(
                    item_id=ri.item.id,
                    name=ri.item.name,
                    final_price=round(ri.price * ri.quantity, 2),
                )
                for ri in saved_items
            ]
            raw_pairs, _, _ = pair_receipt_lines(raw_pass_items, saved_ns)
            for ai_line, saved_line in raw_pairs:
                key = text_key(ai_name(ai_line))
                if key and saved_line.item_id in catalog_by_id:
                    aliases_by_store[store_id][key] = catalog_by_id[saved_line.item_id]

    # Build cohort summaries
    cohorts: list[dict[str, Any]] = []
    store_needle = store_filter.lower().strip() if store_filter else None
    for (store_name, fmt), crows in sorted(
        cohort_rows.items(), key=lambda kv: (-len(kv[1]), kv[0][0], kv[0][1])
    ):
        if store_needle and store_needle not in store_name.lower():
            continue
        if len(crows) < min_receipts:
            continue

        all_raw = _aggregate_window(crows, "raw")
        all_replay = _aggregate_window(crows, "replay")
        k = min(window, len(crows) // 2)
        early = _aggregate_window(crows[:k], "replay") if k > 0 else None
        recent = _aggregate_window(crows[-k:], "replay") if k > 0 else None
        cohort_misses = [m for r in crows for m in r["replay"]["misses"]]

        cohorts.append(
            {
                "store": store_name,
                "input_type": fmt,
                "n_receipts": len(crows),
                "n_truth": all_replay["n_truth"],
                "raw": all_raw,
                "replay": all_replay,
                "lift_exact_rate": all_replay["exact_rate"] - all_raw["exact_rate"],
                "lift_edits_per_10": all_raw["edits_per_10"] - all_replay["edits_per_10"],
                "window_size": k,
                "early": early,
                "recent": recent,
                "top_misses": _summarize_misses(cohort_misses, top_misses),
            }
        )

    overall_raw = _aggregate_window(all_rows, "raw")
    overall_replay = _aggregate_window(all_rows, "replay")
    return {
        "n_receipts_replayed": len(all_rows),
        "fuzzy_threshold": fuzzy_threshold,
        "overall": {
            "raw": overall_raw,
            "replay": overall_replay,
            "lift_exact_rate": overall_replay["exact_rate"] - overall_raw["exact_rate"],
            "lift_edits_per_10": overall_raw["edits_per_10"] - overall_replay["edits_per_10"],
        },
        "cohorts": cohorts,
    }


def print_cohort_report(report: dict[str, Any], *, show_misses: bool = False) -> None:
    overall = report["overall"]
    n_total = report["n_receipts_replayed"]
    print(
        f"\nPaired Chronological Replay (id < N, threshold={report['fuzzy_threshold']}) "
        f"— {n_total} receipts\n"
    )
    print(
        f"OVERALL ({overall['replay']['n_truth']} items): "
        f"Empty memory {overall['raw']['exact_rate']:.1%} exact / "
        f"{overall['raw']['edits_per_10']:.2f} edits/10  ->  "
        f"With memory {overall['replay']['exact_rate']:.1%} exact / "
        f"{overall['replay']['edits_per_10']:.2f} edits/10  "
        f"(lift: {overall['lift_exact_rate']:+.1%} exact, "
        f"{-overall['lift_edits_per_10']:+.2f} edits/10)\n"
    )

    cohorts = report["cohorts"]
    if not cohorts:
        print("No cohorts matched the filter / --min-receipts threshold.")
        return

    hdr = (
        f"{'Cohort (Store · Format)':<30} {'N':>4} {'Items':>5} | "
        f"{'Empty':>13} {'Memory':>13} {'Lift':>14} | "
        f"{'Early -> Recent (edits/10)':<28}"
    )
    print(hdr)
    print("-" * len(hdr))
    for c in cohorts:
        label = f"{c['store']} · {c['input_type']}"
        raw_s = f"{c['raw']['exact_rate']:>5.1%} {c['raw']['edits_per_10']:>5.1f}e"
        rep_s = f"{c['replay']['exact_rate']:>5.1%} {c['replay']['edits_per_10']:>5.1f}e"
        lift_s = f"{c['lift_exact_rate']:>+5.1%} {-c['lift_edits_per_10']:>+5.1f}e"
        if c["early"] and c["recent"]:
            trend_s = (
                f"{c['early']['edits_per_10']:.1f} -> {c['recent']['edits_per_10']:.1f} "
                f"({c['recent']['exact_rate']:.0%} ex, k={c['window_size']})"
            )
        else:
            trend_s = "n/a"
        print(
            f"{label[:30]:<30} {c['n_receipts']:>4} {c['n_truth']:>5} | "
            f"{raw_s:>13} {rep_s:>13} {lift_s:>14} | {trend_s:<28}"
        )

    if show_misses:
        print("\nTop recurring misses per cohort (after chronological memory):")
        for c in cohorts:
            if not c["top_misses"]:
                continue
            print(f"\n  [{c['store']} · {c['input_type']}]")
            for m in c["top_misses"]:
                rids = ",".join(f"#{i}" for i in m["receipt_ids"])
                if m["kind"] == "name":
                    detail = (
                        f"raw={m['raw']!r} -> resolved={m['resolved']!r} (truth={m['truth']!r})"
                    )
                elif m["kind"] == "price":
                    detail = f"price {m['resolved']} != {m['truth']}"
                elif m["kind"] == "missed":
                    detail = f"missed truth={m['truth']!r}"
                else:
                    detail = f"extra ai={m['raw']!r}"
                print(f"    {m['count']:>3}x [{m['kind']:<6}] {detail}  ({rids})")


def summarize(rows: list[dict]) -> dict[str, float]:
    return {m: mean(r[m] for r in rows) for m in METRICS} if rows else {}


def print_table(result: dict[str, Any], mode_label: str) -> None:
    rows = result["rows"]
    print(f"\nOCR eval — {mode_label} — {len(rows)} receipts\n")
    hdr = f"{'id':>5} {'store':<22} {'truth':>5} {'ai':>4} {'recall':>7} {'prec':>6} {'name':>6} {'price':>6} {'total':>5}"
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        print(
            f"{r['receipt_id']:>5} {r['store'][:22]:<22} {r['n_truth']:>5} {r['n_ai']:>4} "
            f"{r['item_recall']:>7.0%} {r['item_precision']:>6.0%} {r['name_score']:>6.1f} "
            f"{r['price_acc']:>6.0%} {'  ok' if r['total_ok'] else 'MISS':>5}"
        )
    print("-" * len(hdr))
    means = summarize(rows)
    print(
        f"{'MEAN':>5} {'':<22} {'':>5} {'':>4} "
        f"{means['item_recall']:>7.0%} "
        f"{means['item_precision']:>6.0%} "
        f"{means['name_score']:>6.1f} "
        f"{means['price_acc']:>6.0%} "
        f"{means['total_ok']:>5.0%}"
    )
    if result["ocr_errors"]:
        ids = ", ".join(str(e["receipt_id"]) for e in result["ocr_errors"])
        print(f"\n{len(result['ocr_errors'])} OCR error(s), excluded from the mean: {ids}")
    if result["unscored"]:
        ids = ", ".join(str(i) for i in result["unscored"])
        print(f"{len(result['unscored'])} returned no items, excluded from the mean: {ids}")


def build_payload(result: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    return {
        "mode": "live" if args.live else "stored",
        "corrections": args.corrections if args.live else "as recorded",
        "backend": os.getenv("OCR_BACKEND"),
        "model": os.getenv("OCR_MODEL"),
        "requested_ids": args.receipt_ids,
        "mean": summarize(result["rows"]),
        "receipts": result["rows"],
        "ocr_errors": result["ocr_errors"],
        "unscored": result["unscored"],
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--receipt-ids", type=int, nargs="*", default=None)
    parser.add_argument(
        "--live", action="store_true", help="Re-run OCR instead of scoring stored ocr_data"
    )
    parser.add_argument("--corrections", choices=CORRECTION_MODES, default="global")
    parser.add_argument(
        "--json", dest="json_path", default=None, help="Also write results to this file"
    )
    parser.add_argument(
        "--cohorts",
        action="store_true",
        help="Run drift-free chronological paired replay grouped by store x format",
    )
    parser.add_argument(
        "--show-misses",
        action="store_true",
        help="With --cohorts, print the top recurring misses per cohort",
    )
    parser.add_argument(
        "--store",
        default=None,
        help="With --cohorts, filter reported cohorts to stores matching this substring",
    )
    parser.add_argument(
        "--min-receipts",
        type=int,
        default=DEFAULT_MIN_RECEIPTS,
        help="Minimum receipts required for a cohort to be shown (default: 5)",
    )
    parser.add_argument(
        "--window",
        type=int,
        default=DEFAULT_COHORT_WINDOW,
        help="Early vs. recent window size per cohort (default: 10)",
    )
    parser.add_argument(
        "--top-misses",
        type=int,
        default=DEFAULT_TOP_MISSES,
        help="Number of recurring misses to display per cohort with --show-misses",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    # Loaded here rather than at import, so importing this module (tests) never
    # pulls the real .env into the environment.
    from dotenv import load_dotenv

    load_dotenv("../.env", override=True)
    from app.database import SessionLocal

    args = parse_args(argv)

    if args.cohorts:
        db = SessionLocal()
        try:
            report = run_cohort_replay(
                db,
                store_filter=args.store,
                min_receipts=args.min_receipts,
                window=args.window,
                top_misses=args.top_misses,
            )
        finally:
            db.close()
        print_cohort_report(report, show_misses=args.show_misses)
        if args.json_path:
            with open(args.json_path, "w", encoding="utf-8") as fh:
                json.dump(report, fh, indent=2)
            print(f"\nWrote {args.json_path}")
        return

    limit = resolve_limit(args.limit, args.receipt_ids)

    db = SessionLocal()
    try:
        result = run_eval(
            db,
            receipt_ids=args.receipt_ids,
            limit=limit,
            live=args.live,
            corrections=args.corrections,
        )
    finally:
        db.close()

    if not result["rows"]:
        print(
            "No scoreable receipts found (need completed receipts with ocr_data and saved items)."
        )
    else:
        mode = (
            f"LIVE re-extraction, corrections={args.corrections}"
            if args.live
            else "stored ocr_data (baseline)"
        )
        print_table(result, mode)

    if args.json_path:
        with open(args.json_path, "w", encoding="utf-8") as fh:
            json.dump(build_payload(result, args), fh, indent=2)
        print(f"\nWrote {args.json_path}")


if __name__ == "__main__":
    main()
