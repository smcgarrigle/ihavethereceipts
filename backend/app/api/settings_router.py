"""Settings router — Exclusions Manager page and CRUD API.

Also provides:
  - Feature flag read/write (USDA lookup toggle)
  - Data deletion endpoint
"""

import json
import logging
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session


class DeleteConfirmation(BaseModel):
    confirmation: str = ""


class CurrencyUpdate(BaseModel):
    symbol: str
    code: str


from app.api.templates import templates  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.database import get_db  # noqa: E402
from app.models.exclusion import ExclusionRule  # noqa: E402
from app.services import ext_tokens  # noqa: E402
from app.services import predictions as predictions_service  # noqa: E402
from app.utils.error_pages import error_response  # noqa: E402

logger = logging.getLogger(__name__)
router = APIRouter()

# One definition each, from settings. There were four separate derivations of
# the feature-flags path, which is why the test isolation fixture only ever
# covered one of them.
OCR_FILTERS_PATH = settings.OCR_FILTERS_PATH
FEATURE_FLAGS_PATH = settings.FEATURE_FLAGS_PATH


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_ocr_filters() -> dict[str, Any]:
    """The saved filters, or the curated defaults the PDF parser falls back to.

    This used to fall back to two empty lists, so on a fresh install the
    settings page showed no filters — and saving from that page would have
    written the emptiness over the defaults the parser relies on.
    """
    try:
        with open(OCR_FILTERS_PATH) as f:
            return dict(json.load(f))
    except Exception:
        from app.services.pdf_parser import FALLBACK_JUNK, FALLBACK_SKIP

        return {"skip_keywords": list(FALLBACK_SKIP), "junk_filters": list(FALLBACK_JUNK)}


def _save_ocr_filters(data: dict) -> None:
    with open(OCR_FILTERS_PATH, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def _load_feature_flags() -> dict[str, Any]:
    try:
        with open(FEATURE_FLAGS_PATH) as f:
            return dict(json.load(f))
    except Exception:
        return {"usda_lookup_enabled": True}


def _save_feature_flags(data: dict) -> None:
    FEATURE_FLAGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(FEATURE_FLAGS_PATH, "w") as f:
        json.dump(data, f, indent=2)


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
def settings_page(request: Request, db: Session = Depends(get_db)):
    """Primary settings page — USDA toggle, exclusions, and danger zone."""
    return _render_settings_page(request, db)


@router.get("/exclusions", response_class=HTMLResponse)
def exclusions_page_redirect(_request: Request) -> RedirectResponse:
    """Legacy redirect — /settings/exclusions now lives at /settings."""
    return RedirectResponse(url="/settings", status_code=301)


@router.get("/nutrition-review", response_class=HTMLResponse)
def nutrition_review_page(request: Request, db: Session = Depends(get_db)):
    """Page to review and approve/reject FDC nutrition suggestions."""
    from app.models.item import Item
    from app.models.nutrition_suggestion import NutritionSuggestion

    # Get pending suggestions with item names (active items only)
    suggestions = (
        db.query(NutritionSuggestion, Item)
        .join(Item, NutritionSuggestion.item_id == Item.id)
        .filter(NutritionSuggestion.status == "pending", Item.receipt_items.any())
        .order_by(NutritionSuggestion.match_score.desc())
        .limit(100)
        .all()
    )

    return templates.TemplateResponse(
        request, "pages/nutrition_review.html", {"suggestions": suggestions}
    )


@router.get("/nutrition-review/count")
def nutrition_review_count(db: Session = Depends(get_db)):
    """Return the number of pending nutrition suggestions for active items."""
    from app.models.item import Item
    from app.models.nutrition_suggestion import NutritionSuggestion

    count = (
        db.query(NutritionSuggestion)
        .join(Item, NutritionSuggestion.item_id == Item.id)
        .filter(NutritionSuggestion.status == "pending", Item.receipt_items.any())
        .count()
    )
    return JSONResponse({"count": count})


@router.post("/nutrition-review/{suggestion_id}/{action}")
def handle_nutrition_review_action(suggestion_id: int, action: str, db: Session = Depends(get_db)):
    """Approve or reject a suggestion via HTMX, returns an empty row."""
    from app.models.item import Item
    from app.models.nutrition_suggestion import NutritionSuggestion

    suggestion = (
        db.query(NutritionSuggestion).filter(NutritionSuggestion.id == suggestion_id).first()
    )
    if not suggestion:
        return HTMLResponse("<tr class='hidden'></tr>")

    if action == "approve":
        suggestion.status = "approved"
        # Apply data to item
        item = db.query(Item).filter(Item.id == suggestion.item_id).first()
        if item:
            item.fdc_id = suggestion.fdc_id
            item.nutrients = suggestion.nutrients
    elif action == "reject":
        suggestion.status = "rejected"
    else:
        return HTMLResponse("<tr><td colspan='4' class='text-red-500'>Invalid action</td></tr>")

    db.commit()
    # Return empty response to remove the row from the table via HTMX swap
    return HTMLResponse("")


CORRECTION_SORTS = ("used", "recurred")

# Which lessons the table lists: those the next prompt would carry, or all.
CORRECTION_VIEWS = ("in_use", "all")

# The table's sections, in the order a review produces them. Each says what
# the person did, because the stored field names ("item_hallucinated") only
# describe what the comparison found.
_CORRECTION_GROUPS = (
    ("name", "Names you fixed", "The model read a name one way and you saved it another way."),
    (
        "price",
        "Prices and quantities you fixed",
        "The model read the line but got a number on it wrong.",
    ),
    ("missed", "Lines the model missed", "You added a line the model did not read."),
    ("made_up", "Lines the model made up", "The model read a line that you deleted."),
)

_SOURCE_LABELS = {"image": "Photo", "pdf": "PDF", "paste": "Pasted text"}


def _corrections_query_string(**params: str) -> str:
    """``?a=b`` for the non-empty values, or "" when there are none."""
    kept = {name: value for name, value in params.items() if value}
    return f"?{urlencode(kept)}" if kept else ""


def _corrections_context(
    db: Session,
    store: str,
    input_type: str,
    sort: str = "",
    show: str = "",
) -> dict[str, Any]:
    """Shared context for the corrections page and its action fragments."""
    from app.models import OcrCorrection, Store
    from app.services.correction_service import (
        DISTRIBUTION_BIN,
        INPUT_TYPES,
        correction_distribution,
        list_corrections,
    )

    chosen_type = input_type if input_type in INPUT_TYPES else ""
    chosen_store = store.strip()
    chosen_sort = sort if sort in CORRECTION_SORTS else "used"
    chosen_show = show if show in CORRECTION_VIEWS else "in_use"

    every_row = list_corrections(
        db,
        store_name=chosen_store or None,
        input_type=chosen_type or None,
    )
    in_use_count = sum(1 for r in every_row if r["in_use"])
    rows = every_row if chosen_show == "all" else [r for r in every_row if r["in_use"]]
    if chosen_sort == "recurred":
        # Deletion candidates first: a lesson that keeps being re-recorded
        # after it was sent is the one worth removing.
        rows.sort(
            key=lambda r: (-r["recurred"], -r["used_total"], -r["seen"]),
        )
    else:
        rows.sort(
            key=lambda r: (-r["used_this_week"], -r["seen"], (r["store"] or "").lower()),
        )

    distribution = correction_distribution(
        db,
        store_name=chosen_store or None,
        input_type=chosen_type or None,
    )
    for source in distribution["sources"]:
        source["label"] = _SOURCE_LABELS[source["input_type"]]

    # Everything but the view, so the two view links can each add their own.
    filters = {
        "store": chosen_store,
        "input_type": chosen_type,
        "sort": chosen_sort if chosen_sort != "used" else "",
    }
    return {
        "rows": rows,
        "groups": [
            {
                "kind": kind,
                "title": title,
                "blurb": blurb,
                "rows": [r for r in rows if r["kind"] == kind],
            }
            for kind, title, blurb in _CORRECTION_GROUPS
        ],
        "distribution": distribution,
        "source_labels": _SOURCE_LABELS,
        "distribution_bin": DISTRIBUTION_BIN,
        "chosen_show": chosen_show,
        "in_use_count": in_use_count,
        "all_count": len(every_row),
        "in_use_href": "/settings/corrections" + _corrections_query_string(**filters),
        "all_href": "/settings/corrections" + _corrections_query_string(**filters, show="all"),
        # Row actions post back with the same filters and view, so the panel
        # they swap in is the one the person was looking at.
        "action_qs": _corrections_query_string(
            **filters, show="all" if chosen_show == "all" else ""
        ),
        "stores": sorted(
            {
                name
                for (name,) in db.query(Store.name)
                .join(OcrCorrection, OcrCorrection.store_id == Store.id)
                .distinct()
                .all()
            }
            | ({chosen_store} if chosen_store else set()),
            key=str.lower,
        ),
        "input_types": INPUT_TYPES,
        "chosen_store": chosen_store,
        "chosen_type": chosen_type,
        "chosen_sort": chosen_sort,
        "sorts": CORRECTION_SORTS,
        "total_seen": sum(r["seen"] for r in rows),
        "total_recurred": sum(1 for r in rows if r["recurred"] >= 2),
    }


@router.get("/corrections", response_class=HTMLResponse)
def corrections_page(
    request: Request,
    db: Session = Depends(get_db),
    store: str = "",
    input_type: str = "",
    sort: str = "",
    show: str = "",
):
    """Every lesson the OCR prompt can draw on, one row per distinct correction.

    An unknown input type or sort is treated as no filter rather than an error:
    the value arrives in a query string, so a stale bookmark should show the
    unfiltered page instead of a 422.
    """
    return templates.TemplateResponse(
        request,
        "pages/corrections.html",
        _corrections_context(db, store, input_type, sort, show),
    )


# ---------------------------------------------------------------------------
# Corrections page actions
#
# Removing is suppression, not deletion: the lesson keeps its history and the
# decision survives re-saving the receipt it came from (CM-08), which is what
# makes undo a second call rather than a resurrection. CSRF rides on the
# htmx:configRequest listener in layouts/base.html.
# ---------------------------------------------------------------------------

_CORRECTION_ACTIONS = ("remove", "restore", "pin", "unpin")


@router.post("/corrections/{content_key}/{action}", response_class=HTMLResponse)
def correction_action(
    content_key: str,
    action: str,
    request: Request,
    db: Session = Depends(get_db),
    store: str = "",
    input_type: str = "",
    sort: str = "",
    show: str = "",
):
    """Remove, restore, pin or unpin one lesson, then re-render the panel.

    The lesson is addressed by content key, so the decision outlives the
    correction row it was made about. A key with no stored row left is a 404:
    the page only offers actions on rows it rendered.
    """
    from app.models import OcrCorrection
    from app.services.correction_service import set_pinned, set_suppressed

    if action not in _CORRECTION_ACTIONS:
        return error_response(request, 404, f"Unknown correction action: {action}")

    correction = db.query(OcrCorrection).filter(OcrCorrection.content_key == content_key).first()
    if correction is None:
        return error_response(request, 404, "That correction no longer exists.")

    if action == "remove":
        set_suppressed(db, correction, True)
    elif action == "restore":
        set_suppressed(db, correction, False)
    elif action == "pin":
        set_pinned(db, correction, True)
    else:
        set_pinned(db, correction, False)

    logger.info("Correction %s: %s", action, content_key)

    context = _corrections_context(db, store, input_type, sort, show)
    # The undo bar is only offered straight after a removal. A restore says so
    # instead, so the two never appear together.
    summary = _correction_summary(correction)
    if action == "remove":
        context["removed"] = summary
        context["removed_key"] = content_key
    elif action == "restore":
        context["undone"] = summary

    return templates.TemplateResponse(request, "fragments/corrections_table.html", context)


def _correction_summary(correction: Any) -> str:
    """A short label for the undo bar. Escaped by the template, not here."""
    before = (correction.ai_value or "(missing)").strip()
    after = (correction.approved_value or "(removed)").strip()
    return f"{before} → {after}"


def _render_settings_page(request: Request, db: Session) -> HTMLResponse:
    """Shared render logic for the settings page."""
    analytics_rules = (
        db.query(ExclusionRule)
        .filter(ExclusionRule.scope == "analytics")
        .order_by(ExclusionRule.pattern)
        .all()
    )
    prediction_rules = (
        db.query(ExclusionRule)
        .filter(ExclusionRule.scope == "predictions")
        .order_by(ExclusionRule.pattern)
        .all()
    )
    ocr = _load_ocr_filters()
    flags = _load_feature_flags()

    # Active OCR model + today's call count. Previously a badge in the receipts
    # page header; it belongs here next to the OCR success rating.
    import os

    from app.services.ocr import gemini_model_label, get_backend, get_daily_usage

    backend = get_backend()
    if backend == "gemini":
        ocr_model_name = gemini_model_label()
    elif backend == "openrouter":
        # OpenRouter has no default model; an unset value is a real state the
        # user needs to see, not something to paper over with a placeholder.
        ocr_model_name = os.getenv("OCR_MODEL") or "not set"
    else:
        ocr_model_name = os.getenv("OCR_MODEL", "llava:7b")

    return templates.TemplateResponse(
        request,
        "pages/settings.html",
        {
            "analytics_rules": analytics_rules,
            "prediction_rules": prediction_rules,
            "skip_keywords": ocr.get("skip_keywords", []),
            "junk_filters": ocr.get("junk_filters", []),
            "usda_lookup_enabled": flags.get("usda_lookup_enabled", True),
            "nutrition_outlier_percentile": flags.get("nutrition_outlier_percentile", 95),
            "protein_roi_target": flags.get("protein_roi_target", 0.20),
            "ocr_backend": backend,
            "ocr_model": ocr_model_name,
            "ocr_usage": get_daily_usage(),
            "currency_symbol": flags.get("currency_symbol", "$"),
            "currency_code": flags.get("currency_code", "USD"),
            "tokens": ext_tokens.active_tokens(db),
            "ext_max": ext_tokens.MAX_ACTIVE_TOKENS,
        },
    )


# ---------------------------------------------------------------------------
# DB-backed rules (analytics + predictions)
# ---------------------------------------------------------------------------


@router.post("/exclusions/rules", response_class=HTMLResponse)
def add_rule(
    request: Request,
    db: Session = Depends(get_db),
    scope: str = Form(""),
    pattern: str = Form(""),
    reason: str = Form(""),
):
    """Add an exclusion rule. Returns an updated list fragment for the relevant scope."""
    pattern = pattern.strip()
    reason = reason.strip()

    if not pattern or scope not in ("analytics", "predictions"):
        return HTMLResponse("<p class='text-red-500 text-sm'>Invalid scope or empty pattern.</p>")

    # Avoid duplicates
    existing = (
        db.query(ExclusionRule)
        .filter(ExclusionRule.scope == scope, ExclusionRule.pattern == pattern)
        .first()
    )
    if not existing:
        rule = ExclusionRule(scope=scope, pattern=pattern, reason=reason.strip() or None)
        db.add(rule)
        db.commit()
        # Invalidate prediction cache so new rules take effect immediately
        predictions_service._cadence_cache["data"] = None

    return _render_rules_list(request, db, scope)


@router.delete("/exclusions/rules/{rule_id}", response_class=HTMLResponse)
def delete_rule(rule_id: int, request: Request, db: Session = Depends(get_db)):
    """Delete an exclusion rule and return the updated list for that scope."""
    rule = db.query(ExclusionRule).filter(ExclusionRule.id == rule_id).first()
    if rule:
        scope = rule.scope
        db.delete(rule)
        db.commit()
        predictions_service._cadence_cache["data"] = None
        return _render_rules_list(request, db, scope)
    return HTMLResponse("")


def _render_rules_list(request: Request, db: Session, scope: str) -> HTMLResponse:
    rules = (
        db.query(ExclusionRule)
        .filter(ExclusionRule.scope == scope)
        .order_by(ExclusionRule.pattern)
        .all()
    )
    return templates.TemplateResponse(
        request,
        "fragments/exclusion_rules_list.html",
        {"rules": rules, "scope": scope},
    )


# ---------------------------------------------------------------------------
# JSON-backed OCR filters
# ---------------------------------------------------------------------------


@router.post("/exclusions/ocr/{filter_type}", response_class=HTMLResponse)
def add_ocr_filter(filter_type: str, request: Request, value: str = Form("")):
    """Add a skip keyword or junk filter. Returns the updated list fragment."""
    value = value.strip()
    if filter_type not in ("skip_keywords", "junk_filters") or not value:
        return HTMLResponse(
            "<p class='text-red-500 text-sm'>Invalid filter type or empty value.</p>"
        )

    data = _load_ocr_filters()
    if value not in data.get(filter_type, []):
        data.setdefault(filter_type, []).append(value)
        _save_ocr_filters(data)

    return _render_ocr_list(request, filter_type, data[filter_type])


@router.delete("/exclusions/ocr/{filter_type}", response_class=HTMLResponse)
def delete_ocr_filter(filter_type: str, request: Request, value: str = ""):
    """Remove a skip keyword or junk filter by value."""
    if filter_type not in ("skip_keywords", "junk_filters"):
        return HTMLResponse("")

    data = _load_ocr_filters()
    items = data.get(filter_type, [])
    data[filter_type] = [i for i in items if i != value]
    _save_ocr_filters(data)
    return _render_ocr_list(request, filter_type, data[filter_type])


def _render_ocr_list(request: Request, filter_type: str, items: list) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "fragments/ocr_filter_list.html",
        {"filter_type": filter_type, "items": items},
    )


# ---------------------------------------------------------------------------
# TruePriceMemory browser extension tokens
# ---------------------------------------------------------------------------


def _render_ext_tokens(
    request: Request, db: Session, new_token: str | None = None, at_cap: bool = False
) -> HTMLResponse:
    response = templates.TemplateResponse(
        request,
        "fragments/ext_tokens.html",
        {
            "tokens": ext_tokens.active_tokens(db),
            "ext_max": ext_tokens.MAX_ACTIVE_TOKENS,
            "new_token": new_token,
            "at_cap": at_cap,
        },
    )
    # The body can carry a secret that is shown exactly once.
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/extension/tokens", response_class=HTMLResponse)
def create_extension_token(
    request: Request, name: str = Form(""), db: Session = Depends(get_db)
) -> HTMLResponse:
    """Create an extension token and show its secret once."""
    created = ext_tokens.create_token(db, name)
    if created is None:
        return _render_ext_tokens(request, db, at_cap=True)
    _row, secret = created
    return _render_ext_tokens(request, db, new_token=secret)


@router.delete("/extension/tokens/{token_id}", response_class=HTMLResponse)
def revoke_extension_token(
    token_id: int, request: Request, db: Session = Depends(get_db)
) -> HTMLResponse:
    """Revoke a token. Revoking one that is gone is not an error."""
    ext_tokens.revoke_token(db, token_id)
    return _render_ext_tokens(request, db)


# ---------------------------------------------------------------------------
# Feature flags
# ---------------------------------------------------------------------------


@router.get("/flags")
def get_flags() -> JSONResponse:
    """Return current feature flag state."""
    return JSONResponse(_load_feature_flags())


@router.post("/flags/usda-lookup")
def toggle_usda_lookup(enabled: bool) -> JSONResponse:
    """Enable or disable USDA enrichment lookups globally. Existing data is preserved."""
    flags = _load_feature_flags()
    flags["usda_lookup_enabled"] = enabled
    _save_feature_flags(flags)
    logger.info("USDA lookup %s via settings toggle.", "enabled" if enabled else "disabled")
    return JSONResponse({"success": True, "usda_lookup_enabled": enabled})


@router.post("/flags/ocr-hint")
def dismiss_ocr_hint(dismissed: bool = True) -> JSONResponse:
    """Hide the dashboard's cloud-OCR suggestion.

    Local models are a supported OCR backend, so a user running one has already
    made their choice and should not keep being told about Gemini.
    """
    flags = _load_feature_flags()
    flags["ocr_hint_dismissed"] = dismissed
    _save_feature_flags(flags)
    return JSONResponse({"success": True, "ocr_hint_dismissed": dismissed})


@router.post("/flags/nutrition-outlier-percentile")
def set_nutrition_outlier_percentile(percentile: int) -> JSONResponse:
    """Set the percentile cutoff for nutrition outlier capping (0 = off)."""
    from app.api.trends_nutrition import ALLOWED_PERCENTILES

    if percentile not in ALLOWED_PERCENTILES:
        return JSONResponse(
            {
                "success": False,
                "error": f"Percentile must be one of {sorted(ALLOWED_PERCENTILES)}.",
            },
            status_code=422,
        )
    flags = _load_feature_flags()
    flags["nutrition_outlier_percentile"] = percentile
    _save_feature_flags(flags)
    logger.info("Nutrition outlier percentile set to %s via settings.", percentile)
    return JSONResponse({"success": True, "nutrition_outlier_percentile": percentile})


@router.post("/flags/protein-roi-target")
def set_protein_roi_target(target: float) -> JSONResponse:
    """Set the cost-per-gram-of-protein target used to color the Protein ROI ranking."""
    if not (0.01 <= target <= 5.00):
        return JSONResponse(
            {"success": False, "error": "Target must be between $0.01 and $5.00 per gram."},
            status_code=422,
        )
    target = round(target, 2)
    flags = _load_feature_flags()
    flags["protein_roi_target"] = target
    _save_feature_flags(flags)
    logger.info("Protein ROI target set to $%s/g via settings.", target)
    return JSONResponse({"success": True, "protein_roi_target": target})


@router.post("/flags/currency")
def set_currency(body: CurrencyUpdate) -> JSONResponse:
    """Set the global currency symbol and code."""
    flags = _load_feature_flags()
    flags["currency_symbol"] = body.symbol
    flags["currency_code"] = body.code.upper()
    _save_feature_flags(flags)
    logger.info(
        "Currency set to %s (%s) via settings.", flags["currency_code"], flags["currency_symbol"]
    )
    return JSONResponse(
        {
            "success": True,
            "currency_symbol": flags["currency_symbol"],
            "currency_code": flags["currency_code"],
        }
    )


@router.post("/flags/nutrition-catchup")
def toggle_nutrition_catchup(enabled: bool) -> JSONResponse:
    """Enable or disable automatic background nutrition catch-up."""
    flags = _load_feature_flags()
    flags["nutrition_catchup_enabled"] = enabled
    _save_feature_flags(flags)
    logger.info("Nutrition catch-up %s via settings toggle.", "enabled" if enabled else "disabled")
    return JSONResponse({"success": True, "nutrition_catchup_enabled": enabled})


@router.post("/flags/nutrition-catchup-threshold")
def set_nutrition_catchup_threshold(threshold: float) -> JSONResponse:
    """Set the coverage threshold to trigger nutrition catch-up (0-100)."""
    if not (0.0 <= threshold <= 100.0):
        return JSONResponse(
            {"success": False, "error": "Threshold must be between 0 and 100."},
            status_code=422,
        )
    flags = _load_feature_flags()
    flags["nutrition_catchup_threshold"] = threshold
    _save_feature_flags(flags)
    logger.info("Nutrition catch-up threshold set to %s via settings.", threshold)
    return JSONResponse({"success": True, "nutrition_catchup_threshold": threshold})


# ---------------------------------------------------------------------------
# Data deletion
# ---------------------------------------------------------------------------


@router.delete("/data/all")
def delete_all_data(body: "DeleteConfirmation", db: Session = Depends(get_db)) -> JSONResponse:
    """Permanently delete all user data.

    Requires JSON body: {"confirmation": "i understand"} (case-insensitive).
    Preserves database schema — only truncates data rows.
    """
    confirmation = (body.confirmation or "").strip().lower()
    if confirmation != "i understand":
        return JSONResponse(
            {"success": False, "error": "Confirmation text did not match."}, status_code=403
        )

    try:
        from app.models.item import Item, ItemMatchIgnore
        from app.models.receipt import Receipt, ReceiptItem
        from app.models.store import Store

        # Delete in dependency order (children before parents)
        db.query(ItemMatchIgnore).delete()
        db.query(ReceiptItem).delete()
        db.query(Receipt).delete()
        db.query(Item).delete()
        db.query(Store).delete()
        db.query(ExclusionRule).delete()
        db.commit()

        logger.warning("All user data deleted via settings page.")
        return JSONResponse({"success": True, "message": "All data deleted successfully."})
    except Exception as e:
        db.rollback()
        logger.error("Data deletion failed: %s", e)
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)
