"""
OCR Service — Multi Backend
---------------------------
Controlled by the OCR_BACKEND environment variable:

  OCR_BACKEND=local   (default) — LLaVA via Ollama or LM Studio
  OCR_BACKEND=gemini             — Google Gemini API (original behavior)
  OCR_BACKEND=openrouter         — your own OpenRouter account (hosted)

Local backend env vars:
  OCR_BACKEND_URL=http://localhost:11434/v1   (Ollama default)
  OCR_MODEL=llava:7b                          (default, fits in 6GB VRAM)

Gemini backend env vars:
  GEMINI_API_KEY=<your key>
  GEMINI_MODEL_NAME=auto                       (default: newest flash model; or pin one)

OpenRouter backend env vars (see README.md):
  OPENROUTER_API_KEY=<your key>
  OCR_MODEL=<any model accepting image input — no default>
  OPENROUTER_ALLOW_PAID=1       (opt in to non-":free" models)
  OPENROUTER_ALLOW_TRAINING=1   (drop provider.data_collection=deny)

  Receipts leave this machine. Requests carry provider.data_collection=deny,
  so providers that retain or train on inputs are refused; whether a given
  model has an endpoint left under that policy depends on its providers.
"""

import base64
import datetime
import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel as _SchemaBase

from app.core.config import settings
from app.services import processing_log
from app.services.pdf_parser import parse_pdf_receipt
from app.utils.api_keys import configured_key
from app.utils.item_parsing import is_weight_priced, weighted_unit_price

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Backend selection
# ---------------------------------------------------------------------------
# Seconds to wait for a local model to answer. 3 minutes: long enough for a
# normal model on a normal receipt, short enough that a wrong address fails
# while you are still looking at the screen. Override with OCR_TIMEOUT_SECONDS.
DEFAULT_LOCAL_READ_TIMEOUT = 180.0
# Per-request budget for Gemini API calls (upload + generation). Google's SDK
# defaults HttpOptions.timeout to None (infinite wait) and 5 internal retries.
DEFAULT_GEMINI_TIMEOUT_SECONDS = 60.0


def get_backend() -> str:
    """Dynamically lookup the OCR backend from environment."""
    return os.getenv("OCR_BACKEND", "local").lower()


# Usage tracker (used by both backends). Absolute via settings: these were
# CWD-relative, and this module creates CACHE_DIR at import, so importing from
# backend/ made a second data/ directory there.
USAGE_TRACKER_FILE = settings.OCR_USAGE_PATH
CACHE_DIR = settings.OCR_CACHE_DIR
CACHE_DIR.mkdir(parents=True, exist_ok=True)


# Global usage cache to avoid redundant disk reads (Audit #20.125)
_usage_cache: dict[str, Any] = {"date": None, "count": 0}
_usage_lock = threading.Lock()


def get_daily_usage() -> int:
    global _usage_cache
    with _usage_lock:
        try:
            today = datetime.date.today().isoformat()

            # Return cached value if matches today
            if _usage_cache["date"] == today:
                return int(_usage_cache["count"])

            if not USAGE_TRACKER_FILE.exists():
                return 0

            data = json.loads(USAGE_TRACKER_FILE.read_text())
            count = int(data.get("count", 0)) if data.get("date") == today else 0

            # Update cache
            _usage_cache["date"] = today
            _usage_cache["count"] = count
            return count
        except Exception as e:
            logger.warning(f"Error reading usage stats: {e}")
            return 0


def increment_daily_usage():
    global _usage_cache
    with _usage_lock:
        try:
            today = datetime.date.today().isoformat()
            current_count = 0
            if USAGE_TRACKER_FILE.exists():
                try:
                    data = json.loads(USAGE_TRACKER_FILE.read_text())
                    if data.get("date") == today:
                        current_count = data.get("count", 0)
                except Exception as e:
                    logger.warning(f"Error parsing usage tracker JSON: {e}")

            new_count = current_count + 1
            USAGE_TRACKER_FILE.write_text(json.dumps({"date": today, "count": new_count}))
            # Update cache
            _usage_cache["date"] = today
            _usage_cache["count"] = new_count
        except Exception as e:
            logger.warning(f"Error updating usage stats: {e}")


# ---------------------------------------------------------------------------
# Shared OCR prompt (used by both backends)
# ---------------------------------------------------------------------------
RECEIPT_PROMPT = """Extract grocery receipt data into JSON.
Output ONLY JSON. No markdown. No fences.

Fields:
- store_name: string
- purchase_date: YYYY-MM-DD
- total_amount: number
- subtotal: number
- tax: number
- items: list of {name, base_price, final_price, quantity, weight, unit_type, unit_price, is_bulk, discounts: [{amount, description}], fees: [{amount, description, type}]}

Rules:
1. base_price = The line total BEFORE discounts (usually Quantity * Unit Price). If the receipt has "Price" and "You Pay" columns, use "Price" as base_price.
2. final_price = The line total AFTER discounts and fees. If the receipt has "Price" and "You Pay" columns, use "You Pay" as final_price.
3. unit_price = The price of ONE unit: per lb/oz when a weight or size is known, otherwise per item ($1.99 each). If multiple prices exist (original and discounted), use the DISCOUNTED unit price.
4. If weights (lb/oz) exist ON THE RECEIPT LINE (e.g. "@ 2.49/lb"), extract weight, unit_type="lb", and set is_bulk=true.
5. Prime/Member savings = discounts. Make sure "Member Savings", "Basket Savings", etc. that appear below an item are associated with that item's discounts.
6. CRV/Deposits = fees (type: "crv"). If a CRV tax line appears immediately below an item, add it to that item's fees.
7. Combine multi-line items (item + its specific discounts and fees) into ONE single item entry.
8. PACKAGED SIZE LABELS: If the item name contains a size like "5LB", "2.5LB", "16OZ", etc., that is the size of ONE package, not a per-weight price:
   - Set weight = the numeric value (e.g. 5), unit_type = the unit (e.g. "lb")
   - Leave is_bulk = false — the line is sold by the package, not by weight
   - Set quantity = the number of packages purchased (do NOT force it to 1)
   - Set unit_price = final_price / (quantity * weight), the price of ONE unit of unit_type (e.g. three 15OZ cans for $3.87 → 3.87 / (3 * 15) = $0.086/oz)
   - Strip the size from the name and clean it up (e.g. "RUSSET POT 5LB" → "RUSSET POTATOES")
   - Examples: "365WFM RUSSET POT 5LB" qty 1 → weight=5, unit_type="lb", is_bulk=false, unit_price=final_price/5
9. is_bulk = true ONLY when the receipt itself prices the line by weight (a "@ $2.49/lb" line, or bulk bins where weight appears in the quantity column). It is false for discrete units — cans, boxes, bags with a printed size, each. When is_bulk = true, set quantity = 1 (never copy the weight into quantity), put the TOTAL weight bought in weight, and set unit_price = final_price / weight.
10. Store Assignment for Amazon/Delivery: If the receipt is from Amazon.com (e.g. Order Summary) but contains "Whole Foods", "Whole Foods Market", "Wholefoods" or a physical Whole Foods address/pickup location (e.g. "Potrero Hill", "450 RHODE ISLAND ST"), set store_name to "Whole Foods Market".
11. CRITICAL: You MUST extract EVERY single purchased item on the receipt. Do NOT skip, consolidate, or summarize items. If there are 20 items on the receipt, your JSON array MUST contain exactly 20 items.
12. ITEM NAMES: Do NOT include quantity/price strings like "Qty: 1 @ $3.39 each" in the item name. The item name should only be the actual product description (e.g., "Organic Garnet Sweet Potato, 1 Each"). Ensure the name is separated from the quantity line.
"""


# ---------------------------------------------------------------------------
# Structured output schema — Gemini path only. Mirrors the prompt's field
# spec so the API is contractually bound to valid JSON; local models keep
# the json-repair fallback.
# ---------------------------------------------------------------------------


class _DiscountSchema(_SchemaBase):
    amount: float
    description: str


class _FeeSchema(_SchemaBase):
    amount: float
    description: str
    type: str


class _LineItemSchema(_SchemaBase):
    name: str
    base_price: float
    final_price: float
    quantity: float
    weight: float | None = None
    unit_type: str | None = None
    unit_price: float | None = None
    is_bulk: bool = False
    discounts: list[_DiscountSchema] = []
    fees: list[_FeeSchema] = []


class _ReceiptSchema(_SchemaBase):
    store_name: str
    purchase_date: str
    total_amount: float
    subtotal: float | None = None
    tax: float | None = None
    items: list[_LineItemSchema]


# ---------------------------------------------------------------------------
# JSON extraction helper (shared)
# ---------------------------------------------------------------------------
def _extract_json(raw: str) -> dict:
    """Pull a JSON object out of a LLaVA response, handling common quirks."""
    import json_repair  # handles LLM JSON quirks like missing commas, truncation

    text = raw.strip()

    # Strip markdown code fences: ```json ... ``` or ``` ... ```
    if text.startswith("```"):
        lines = text.split("\n")
        lines = [line for line in lines if not line.strip().startswith("```")]
        text = "\n".join(lines).strip()

    # Find the outermost JSON object
    if "{" in text:
        start = text.find("{")
        # Find the last closing brace to help with truncated outputs
        end = text.rfind("}")
        if end > start:
            text = text[start : end + 1]
        else:
            text = text[start:]
    else:
        logger.error(f"No JSON object found in response. Raw:\n{raw[:1000]}")
        raise json.JSONDecodeError("No JSON object found", raw, 0)

    # Try strict parse first, fall back to json_repair for malformed output
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        logger.warning(f"Strict JSON parse failed ({e}), trying json_repair...")
        data = json_repair.loads(text)
        if not isinstance(data, dict):
            raise json.JSONDecodeError(
                f"json_repair returned non-dict: {type(data)}", text, 0
            ) from e
        logger.info("json_repair successfully fixed malformed JSON")

    # Map inconsistent field names from smaller models to the expected schema
    data = _map_schema(data)

    if "store_name" in data and data["store_name"]:
        from app.services.store_utils import normalize_store_name

        data["store_name"] = normalize_store_name(data["store_name"])

    # Override store name to Whole Foods Market if it's an Amazon receipt with Whole Foods indicators
    store_name_lower = (data.get("store_name") or "").lower()
    if "amazon" in store_name_lower or store_name_lower in ["unknown store", ""]:
        raw_lower = raw.lower()
        if any(
            term in raw_lower
            for term in ["whole foods", "wholefoods", "450 rhode island", "potrero hill"]
        ):
            data["store_name"] = "Whole Foods Market"

    return data


def _map_schema(data: dict) -> dict:
    """Translate alternative field names into the project's canonical schema."""
    # Canonical mapping (case-insensitive keys)
    mapping = {
        "store location": "store_name",
        "store name": "store_name",
        "date of purchase": "purchase_date",
        "purchase date": "purchase_date",
        "date": "purchase_date",
        "net amount": "total_amount",
        "amount paid": "total_amount",
        "total cost": "total_amount",
        "total": "total_amount",
        "net": "total_amount",
        "grand total": "total_amount",
        "subtotal": "subtotal",
        "sub-total": "subtotal",
        "tax": "tax",
        "tax amount": "tax",
        "itemized list of items": "items",
        "items": "items",
    }

    # Standardize top-level keys
    current_keys = list(data.keys())
    for key in current_keys:
        lower_key = key.lower().strip()
        if lower_key in mapping:
            target = mapping[lower_key]
            if target not in data or not data[target]:
                data[target] = data.pop(key)

    # Item-level mapping
    if "items" in data and isinstance(data["items"], list):
        item_mapping = {
            "item": "name",
            "item name": "name",
            "description": "name",
            "name": "name",
            "unit price": "unit_price",
            "unit_price": "unit_price",
            "rate": "unit_price",
            "price": "unit_price",  # Map ambiguous 'price' to unit_price if possible
            "base_price": "base_price",
            "line total": "base_price",
            "total line price": "base_price",
            "total cost": "final_price",
            "total": "final_price",
            "cost": "final_price",
            "quantity": "quantity",
            "qty": "quantity",
            "amount": "final_price",
        }
        new_items = []
        for item in data["items"]:
            if not isinstance(item, dict):
                continue

            # Map item keys
            for ik, _iv in list(item.items()):
                lower_ik = ik.lower().strip()
                if lower_ik in item_mapping:
                    target = item_mapping[lower_ik]
                    if target not in item or not item[target]:
                        item[target] = item.pop(ik)

            # Ensure numeric fields are actually numbers
            for num_field in [
                "base_price",
                "final_price",
                "quantity",
                "weight",
                "unit_price",
            ]:
                val = item.get(num_field)
                if val is not None and isinstance(val, str):
                    try:
                        clean_val = val.replace("$", "").replace(",", "").strip()
                        item[num_field] = float(clean_val)
                    except ValueError:
                        pass

            # Logic to resolve conflicts between unit_price and base_price
            qty = item.get("quantity", 1) or 1
            up = item.get("unit_price")
            bp = item.get("base_price")
            fp = item.get("final_price")

            # If we have unit_price but no base_price (line total), calculate it
            if up is not None and bp is None:
                item["base_price"] = round(up * qty, 2)

            # If we have base_price but no unit_price, calculate it from base_price
            elif bp is not None and up is None and qty > 0:
                item["unit_price"] = round(bp / qty, 4)

            # If everything is missing except final_price, assume it's the base
            elif fp is not None and bp is None and up is None:
                item["base_price"] = fp
                item["unit_price"] = round(fp / qty, 4)

            # Always prefer final_price for unit_price when it's available
            # (final_price = actual price paid; base_price = MSRP before discounts)
            if fp is not None and qty > 0:
                item["unit_price"] = round(fp / qty, 4)

            # --- Size Extraction ---
            # Extract weights/counts from the item name if weight/unit_type are missing.
            # This catches packaged items like "RUSSET POT 5LB" where the AI missed it.
            if not item.get("weight") and not item.get("unit_type"):
                name = item.get("name", "")
                import re

                match = re.search(
                    r"([\d\.]+)\s*(oz|lb|g|kg|ml|l|gal|pt|qt|ct|pk)\b", name, re.IGNORECASE
                )
                if match:
                    try:
                        weight_val = float(match.group(1))
                        unit_val = match.group(2).lower()
                        item["weight"] = weight_val
                        item["unit_type"] = unit_val
                        # A size printed in the name is a package label, not a
                        # pricing basis -- "BEANS 15OZ" is sold by the can. Leave
                        # is_bulk as the model read it off the receipt line.

                        # unit_price is the price of one unit of unit_type, so
                        # the line total is divided by the number of packages as
                        # well as the size of one. A size parsed out of the name
                        # is always a package size, never a total weight bought,
                        # so this never takes the weight-priced branch, however
                        # the quantity happens to compare to it.
                        effective_price = fp if fp is not None else (bp or 0)
                        recomputed = weighted_unit_price(
                            effective_price, qty, weight_val, weight_priced=False
                        )
                        if recomputed is not None:
                            item["unit_price"] = recomputed

                        # Strip the extracted size from the name
                        new_name = name[: match.start()] + name[match.end() :]
                        new_name = re.sub(r"\s+", " ", new_name).strip()
                        item["name"] = new_name
                    except ValueError:
                        pass
            elif item.get("weight") and item.get("unit_type"):
                # The model supplied a weight. Whether that makes the line
                # weight-priced is its call (is_bulk), or qty == weight when
                # bulk bins print weight in the quantity column (e.g. Rainbow
                # Grocery). For weight-priced lines, normalize quantity=1 and
                # is_bulk=True so the review screen opens in bulk mode instead
                # of recording noisy one-off quantity corrections.
                weight_priced = is_weight_priced(qty, item["weight"], bool(item.get("is_bulk")))
                if weight_priced:
                    item["is_bulk"] = True
                    item["quantity"] = 1.0
                    qty = 1.0
                effective_price = fp if fp is not None else (item.get("base_price") or 0)
                recomputed = weighted_unit_price(
                    effective_price,
                    qty,
                    item["weight"],
                    weight_priced,
                )
                if recomputed is not None:
                    item["unit_price"] = recomputed
            # --- End Size Extraction ---

            new_items.append(item)
        data["items"] = new_items

    # Cleanup top-level numbers
    for num_field in ["total_amount", "subtotal", "tax"]:
        val = data.get(num_field)
        if val is not None and isinstance(val, str):
            try:
                clean_val = val.replace("$", "").replace(",", "").strip()
                data[num_field] = float(clean_val)
            except ValueError:
                pass

    return data


def _error_result(msg: str) -> dict:
    return {
        "store_name": "Unknown Store",
        "purchase_date": None,
        "items": [],
        "total_amount": 0.0,
        "error": msg,
    }


# ===========================================================================
# LOCAL BACKEND  (LLaVA via Ollama or LM Studio)
# Also serves OPENROUTER — both speak the OpenAI chat-completions protocol,
# so only the client construction and model selection differ.
# ===========================================================================

OPENROUTER_URL = "https://openrouter.ai/api/v1"
# Models that are free, accept images, and are served under a zero-retention
# policy change often, so the app does not carry a list. This query returns the
# current set; README.md points users at it.
OPENROUTER_MODEL_FILTER_URL = (
    "https://openrouter.ai/models?zdr=true&max_price=0&input_modalities=image"
)
# Deliberately no default model: OpenRouter serves hundreds at wildly different
# prices and capabilities, and choosing one on the user's behalf could bill them.

_local_client = None
_openrouter_client = None


def _local_backend_url() -> str:
    """
    Base URL for whichever OpenAI-compatible backend is active.

    OpenRouter deliberately ignores OCR_BACKEND_URL: that variable points at
    the user's Ollama/LM Studio instance and is usually left set from a
    previous local setup, so honouring it here silently posts receipts at a
    dead localhost port and hangs until the timeout. Override with
    OPENROUTER_BASE_URL if you really are proxying OpenRouter.
    """
    if get_backend() == "openrouter":
        return os.getenv("OPENROUTER_BASE_URL") or OPENROUTER_URL
    return os.getenv("OCR_BACKEND_URL", "http://localhost:11434/v1")


def _get_openrouter_client():
    global _openrouter_client
    if _openrouter_client is None:
        from openai import OpenAI

        api_key = configured_key("OPENROUTER_API_KEY")
        if not api_key:
            raise RuntimeError(
                "OPENROUTER_API_KEY is not set to a real key "
                "(required for OCR_BACKEND=openrouter). Get a free key at "
                "https://openrouter.ai/keys — no payment method required."
            )
        # Hosted API: a 30-minute timeout is pointless here. max_retries=0
        # because the SDK's default of 2 turns one stuck request into three,
        # and the free tier's 50/day budget should not be spent on retries.
        _openrouter_client = OpenAI(
            base_url=_local_backend_url(),
            api_key=api_key,
            timeout=120.0,
            max_retries=0,
        )
        logger.info(f"✓ OpenRouter OCR client initialized → {_local_backend_url()}")
    return _openrouter_client


def _local_read_timeout() -> float:
    """How long to wait for the local model to answer, in seconds.

    Configurable because the right value depends on the model: 180s covers a
    normal vision model on a normal receipt, while a reasoning model emitting
    chain-of-thought can need considerably longer.
    """
    raw = os.getenv("OCR_TIMEOUT_SECONDS", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_LOCAL_READ_TIMEOUT
    return value if value > 0 else DEFAULT_LOCAL_READ_TIMEOUT


def _get_local_client():
    if get_backend() == "openrouter":
        return _get_openrouter_client()

    global _local_client
    if _local_client is None:
        from openai import OpenAI

        url = _local_backend_url()
        # Separate connect and read budgets. A single flat timeout covered both,
        # so an OCR_BACKEND_URL pointing at a host that drops packets rather than
        # refusing them — a firewalled box, a stale Tailscale address, a container
        # that has gone — hung an upload for the whole budget times the retries
        # instead of failing fast with the message _local_error_message gives.
        #
        # Connect is 5s because a local server either answers immediately or is
        # not there. Read is OCR_TIMEOUT_SECONDS (default 180) — long enough for
        # a reasonable local model on a reasonable receipt, and the ceiling is
        # real because max_retries is 0: retrying a hung connection only
        # multiplies the wait. Raise OCR_TIMEOUT_SECONDS if you run a slow
        # reasoning model that needs longer to generate its tokens.
        _local_client = OpenAI(
            base_url=url,
            api_key="ollama",
            timeout=httpx.Timeout(_local_read_timeout(), connect=5.0),
            max_retries=0,
        )
        logger.info(f"✓ Local OCR client initialized → {url}")
    return _local_client


def _openrouter_model() -> str:
    """
    Resolve and validate the OpenRouter model.

    Never auto-detects: client.models.list() returns OpenRouter's entire
    catalogue, so the local backend's "first model wins" heuristic would pick
    an arbitrary — quite possibly paid, quite possibly text-only — model and
    silently ignore OCR_MODEL.
    """
    # Empty counts as unset: the deprecated backend/.env ships `OCR_MODEL=`,
    # which shadows the root .env but is still "set" as far as getenv sees it.
    model = os.getenv("OCR_MODEL") or ""
    if not model:
        raise RuntimeError(
            "OCR_MODEL is not set. The OpenRouter backend has no default — pick "
            "a model that accepts image input. Free, image-capable, "
            f"zero-retention options: {OPENROUTER_MODEL_FILTER_URL}"
        )
    if not model.endswith(":free") and os.getenv("OPENROUTER_ALLOW_PAID") != "1":
        raise RuntimeError(
            f"OCR_MODEL={model!r} is not a ':free' model. OpenRouter bills paid "
            "models against your credit balance. Append ':free', or set "
            "OPENROUTER_ALLOW_PAID=1 to use it deliberately."
        )
    return model


def _openrouter_error_message(exc: Exception, model: str) -> str:
    """
    Turn an OpenRouter failure into something a self-hoster can act on.

    402 and 429 are the two a free-tier user actually hits, and the naive
    reading of each is wrong: a 402 on a ':free' model means a negative
    balance, not an exhausted free tier, and a 429 is the 50/day cap far more
    often than the 20/min one.
    """
    status = getattr(exc, "status_code", None)
    logger.error(f"[OCR] OpenRouter error (status={status}) on {model}: {exc}")

    if status == 402:
        return (
            "OpenRouter returned 402 Payment Required. For a ':free' model this "
            "normally means a negative credit balance rather than an exhausted "
            "free tier — check https://openrouter.ai/credits. If you set "
            "OPENROUTER_ALLOW_PAID=1, this model bills against that balance."
        )
    if status == 429:
        retry_after = None
        try:
            retry_after = exc.response.headers.get("Retry-After")  # type: ignore[attr-defined]
        except Exception:
            pass
        wait = f" Retry after {retry_after}s." if retry_after else ""
        return (
            "OpenRouter rate limit hit (429). Free models allow 20 requests/min "
            "and 50/day until $10 of credits has been purchased (then "
            f"1000/day).{wait} Bulk imports will exhaust this — use the local "
            "backend for large batches."
        )
    if status == 404 and os.getenv("OPENROUTER_ALLOW_TRAINING") != "1":
        return (
            f"OpenRouter could not route {model!r}. Its providers may all train "
            "on inputs, which provider.data_collection=deny refuses — some "
            "models (often free ones) have no endpoint left under that policy, "
            "while others do. Pick a different model "
            f"({OPENROUTER_MODEL_FILTER_URL}), set OPENROUTER_ALLOW_TRAINING=1 "
            "to accept training, or use OCR_BACKEND=local."
        )
    if status == 404:
        return (
            f"OpenRouter has no model {model!r} available to you — it may have "
            f"been retired or renamed. Current options: {OPENROUTER_MODEL_FILTER_URL}"
        )
    return f"OpenRouter error: {exc}"


def _local_error_message(exc: Exception, url: str) -> str:
    """Turn a local-backend failure into something a self-hoster can act on.

    This is the shipped default (``OCR_BACKEND=local``), and it used to return
    ``str(exc)`` — which for the overwhelmingly common case is the single
    phrase "Connection error.": no URL, no mention of what is supposed to be
    listening on it, no way forward. Its OpenRouter counterpart nine lines
    below explains a 402 and links to the credits page; the recommended
    default said nothing.

    start_server.sh already probes this on boot with a good message. This is
    the same information, reaching the runtime path where the upload fails.
    """
    import openai

    logger.error(f"[OCR] Local AI error at {url}: {exc}")

    # APITimeoutError subclasses APIConnectionError, so it goes first. But it
    # covers two different failures, and now that the connect budget is separate
    # from the read budget the connect one is the common case: a host that drops
    # packets rather than refusing them times out on connect, and telling the
    # user their model "did not finish in time" when nothing ever answered sends
    # them looking at the wrong thing. httpx leaves the specific timeout on
    # __cause__, so the two can be told apart.
    if isinstance(exc, openai.APITimeoutError):
        if isinstance(exc.__cause__, httpx.ConnectTimeout):
            return (
                f"Nothing answered at {url}. The address took too long even to "
                "connect, which usually means it is wrong or the host is "
                "unreachable rather than busy — check OCR_BACKEND_URL, or start "
                "Ollama (`ollama serve`) or LM Studio's local server."
            )
        return (
            f"The model at {url} took the receipt but did not finish in "
            f"{_local_read_timeout():.0f}s. A large receipt on a small model can "
            "outlast that — try a smaller image or a quicker model, or raise "
            "OCR_TIMEOUT_SECONDS."
        )
    if isinstance(exc, openai.APIConnectionError | ConnectionError):
        return (
            f"Nothing answered at {url}. The default OCR backend expects a "
            "model server running on this machine: start Ollama "
            "(`ollama serve`, then `ollama pull llava:7b`) or LM Studio's "
            "local server, point OCR_BACKEND_URL at wherever yours listens, "
            "or switch to a hosted model with OCR_BACKEND=gemini or "
            "OCR_BACKEND=openrouter."
        )
    if isinstance(exc, openai.NotFoundError):
        return (
            f"The server at {url} answered but has no such model loaded. Load "
            "one in LM Studio, or `ollama pull` the model named in OCR_MODEL."
        )
    return f"The model at {url} failed: {exc}"


def _openrouter_extra_body() -> dict[str, Any]:
    """
    Per-request provider policy.

    data_collection=deny makes OpenRouter refuse providers that retain or train
    on inputs — enforced server-side, so it does not depend on the user having
    found the right account toggle. Some free models are free *because* the
    provider trains on the data, so this can narrow the available list; opt out
    with OPENROUTER_ALLOW_TRAINING=1.
    """
    if os.getenv("OPENROUTER_ALLOW_TRAINING") == "1":
        logger.warning(
            "[OCR] OPENROUTER_ALLOW_TRAINING=1 — receipts may be retained or "
            "trained on by the serving provider."
        )
        return {}
    return {"provider": {"data_collection": "deny"}}


def _image_to_base64(image_path: str) -> tuple[str, str]:
    """Return (mime_type, base64_string) for a given image path."""
    path = Path(image_path)
    ext = path.suffix.lower()
    mime_map = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }
    mime = mime_map.get(ext, "image/jpeg")
    data = base64.b64encode(path.read_bytes()).decode("utf-8")
    return mime, data


# ---------------------------------------------------------------------------
# Local-backend image pre-processing
# ---------------------------------------------------------------------------
# Qwen2.5-VL and similar vision models divide images into fixed tiles (e.g. 448×448 px).
# A 400×3000 px receipt produces ~10 vertical tiles ≈ 2000+ image tokens, exhausting the
# KV-cache on modest VRAM.  We pre-process images *only* for the local backend:
#   1. Cap height at MAX_LOCAL_HEIGHT (preserving aspect ratio).
#   2. Convert to grayscale — receipt text has no meaningful colour information.
#   3. Re-encode as JPEG at controlled quality to reduce payload size.
# Gemini receives the original file (it handles large images natively).

_LOCAL_MAX_HEIGHT = int(os.getenv("LOCAL_OCR_MAX_HEIGHT", "1600"))  # pixels
_LOCAL_JPEG_QUALITY = int(os.getenv("LOCAL_OCR_JPEG_QUALITY", "85"))  # 1-95


def _preprocess_image_for_local(image_path: str) -> tuple[str, str]:
    """
    Resize and grayscale-convert a receipt image for the local vision model.

    Returns (mime_type, base64_jpeg_string).  Falls back to raw encoding if
    Pillow is unavailable or the image cannot be opened.
    """
    import io

    try:
        from PIL import Image
    except ImportError:
        logger.warning("[OCR] Pillow not available — skipping image pre-processing.")
        return _image_to_base64(image_path)

    try:
        with Image.open(image_path) as img:
            original_w, original_h = img.size

            # 1. Resize if taller than the cap (scale both axes proportionally)
            if original_h > _LOCAL_MAX_HEIGHT:
                scale = _LOCAL_MAX_HEIGHT / original_h
                new_w = max(1, int(original_w * scale))
                img = img.resize((new_w, _LOCAL_MAX_HEIGHT), Image.LANCZOS)
                logger.info(
                    f"[OCR] Resized {original_w}×{original_h} → {new_w}×{_LOCAL_MAX_HEIGHT} "
                    f"(scale={scale:.2f})"
                )
            else:
                logger.info(f"[OCR] Image {original_w}×{original_h} within limit — no resize.")

            # 2. Convert to grayscale (L) then back to RGB for JPEG compatibility
            img = img.convert("L").convert("RGB")

            # 3. Encode to JPEG in-memory
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=_LOCAL_JPEG_QUALITY, optimize=True)
            b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
            logger.info(
                f"[OCR] Pre-processed image: {len(b64) // 1024} KB (quality={_LOCAL_JPEG_QUALITY})"
            )
            return "image/jpeg", b64

    except Exception as e:
        logger.warning(f"[OCR] Image pre-processing failed ({e}) — using raw image.")
        return _image_to_base64(image_path)


def _process_local(image_paths: list[str], prompt_extra: str = "") -> dict:
    """Call local LLaVA/Granite model via OpenAI-compatible API."""
    is_openrouter = get_backend() == "openrouter"
    try:
        client = _get_local_client()
    except RuntimeError as e:  # missing key / paid-model guard
        logger.error(f"[OCR] {e}")
        return _error_result(str(e))
    url = _local_backend_url()

    if is_openrouter:
        # Explicit only — see _openrouter_model() for why auto-detect is unsafe.
        try:
            model = _openrouter_model()
        except RuntimeError as e:
            logger.error(f"[OCR] {e}")
            return _error_result(str(e))
    else:
        # Auto-detect loaded model from LM Studio / Ollama to prevent static locking
        try:
            available = client.models.list()
            if available and available.data:
                model = available.data[0].id
                logger.info(f"[OCR] Auto-detected active local model: {model}")
            else:
                model = os.getenv("OCR_MODEL", "llava:7b")
        except Exception as e:
            logger.warning(f"[OCR] Failed to fetch active models ({e}). Falling back to .env.")
            model = os.getenv("OCR_MODEL", "llava:7b")

    logger.info(f"--- [OCR] {'OPENROUTER' if is_openrouter else 'LOCAL'} BACKEND START ---")
    logger.info(f"[OCR] Model:  {model}")
    logger.info(f"[OCR] Target: {url}")

    # Build content list: text prompt + all images
    content: list[dict[str, Any]] = [{"type": "text", "text": RECEIPT_PROMPT + prompt_extra}]

    encode_start = time.time()
    logger.info(f"[OCR] Encoding {len(image_paths)} image(s) (with pre-processing)...")
    for path in image_paths:
        try:
            mime, b64 = _preprocess_image_for_local(path)
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{b64}"},
                }
            )
        except Exception as e:
            logger.warning(f"[OCR] Could not encode image {path}: {e}")

    encode_duration = time.time() - encode_start
    logger.info(f"[OCR] Encoding complete ({encode_duration:.2f}s)")
    logger.info("[OCR] Sending request to AI... (Waiting for response)")

    try:
        inference_start = time.time()
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": content}],
            temperature=0.3,  # Qwen recommends 0.7 for instruct; we use 0.3 for structured JSON
            top_p=0.8,  # Qwen best practice: tighter sampling for deterministic output
            max_tokens=16384,  # Large receipts (40+ items) can exceed 4K tokens
            presence_penalty=1.5,  # Qwen best practice: prevents item repetition on long receipts
            # Note: top_k=20 is also recommended but not supported via OpenAI-compat API.
            # Configure top_k directly in LM Studio's model settings panel instead.
            **({"extra_body": _openrouter_extra_body()} if is_openrouter else {}),
        )
        inference_duration = time.time() - inference_start
        raw = response.choices[0].message.content

        logger.info(f"[OCR] Inference complete ({inference_duration:.2f}s)")

        # Enhanced terminal output
        print("\n" + "=" * 60)
        print(f"--- [AI RAW RESPONSE: {model}] ---")
        print(raw)
        print("=" * 60 + "\n")

        data = _extract_json(raw)
        data["ocr_model"] = model
        return data
    except json.JSONDecodeError as e:
        logger.error(f"[OCR] JSON parse error: {e}")
        return _error_result(f"Failed to parse AI response as JSON: {e}")
    except Exception as e:
        if is_openrouter:
            return _error_result(_openrouter_error_message(e, model))
        return _error_result(_local_error_message(e, url))


# ===========================================================================
# GEMINI BACKEND  (original implementation, preserved)
# ===========================================================================

_gemini_client = None
_gemini_model = None
_fallback_models: list[str] = []


def _gemini_timeout_seconds() -> float:
    """Per-request timeout for Gemini API calls, in seconds.

    Google's GenAI SDK defaults ``HttpOptions.timeout`` to ``None``, which passes
    ``timeout=None`` to ``httpx`` and blocks the worker thread forever when an
    upload or generation socket stalls. Override with ``GEMINI_TIMEOUT_SECONDS``.
    """
    raw = os.getenv("GEMINI_TIMEOUT_SECONDS", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_GEMINI_TIMEOUT_SECONDS
    return value if value > 0 else DEFAULT_GEMINI_TIMEOUT_SECONDS


def gemini_http_options(timeout_seconds: float | None = None):
    """Bounded ``HttpOptions`` for ``google.genai.Client``.

    ``HttpOptions.timeout`` is in milliseconds. ``HttpRetryOptions(attempts=1)``
    disables the SDK's hidden 5-attempt loop so timeouts do not multiply by 5
    before our model-fallback loop can log a warning and switch models.
    """
    from google.genai import types

    budget = _gemini_timeout_seconds() if timeout_seconds is None else timeout_seconds
    return types.HttpOptions(
        timeout=max(1, round(budget * 1000)),
        retry_options=types.HttpRetryOptions(attempts=1),
    )


def _init_gemini():
    global _gemini_client, _gemini_model, _fallback_models
    if _gemini_client is not None:
        return

    from google import genai

    from app.services.model_manager import model_manager, pinned_gemini_model

    api_key = configured_key("GEMINI_API_KEY")
    if not api_key:
        raise ValueError(
            "GEMINI_API_KEY is not set to a real key (required for "
            "OCR_BACKEND=gemini). The value shipped in .env.example is a "
            "placeholder, and sending it to Google just wastes a round trip — "
            "get a key at https://aistudio.google.com/apikey, or set "
            "OCR_BACKEND=local to keep everything on this machine."
        )

    _gemini_client = genai.Client(api_key=api_key, http_options=gemini_http_options())
    _gemini_model = pinned_gemini_model() or model_manager.get_best_model()
    _fallback_models = model_manager.get_fallback_models()
    logger.info(f"✓ Gemini OCR client initialized. Primary model: {_gemini_model}")


def gemini_model_label() -> str:
    """The Gemini model OCR will use, as a short label, without calling Google.

    Same order as _init_gemini: the client's model once it exists, then
    GEMINI_MODEL_NAME, then the automatic pick from the cached model list.
    """
    if _gemini_model:
        return str(_gemini_model)
    from app.services.model_manager import model_manager, pinned_gemini_model

    pinned = pinned_gemini_model()
    if pinned:
        return pinned

    best = model_manager.peek_best_model()
    return f"{best} (auto)" if best else "auto (picked on first receipt)"


def _make_gemini_generate(model, contents):
    """Single Gemini call — wrapped separately so tenacity can retry it."""
    from google.genai import types
    from google.genai.errors import ClientError

    try:
        return _gemini_client.models.generate_content(
            model=model,
            contents=contents,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=_ReceiptSchema,
            ),
        )
    except ClientError as e:
        # Fail-soft: if this model/API version rejects the schema (400),
        # fall back to prompt-only JSON rather than losing the receipt
        if e.code == 400:
            logger.warning(f"Structured output rejected by {model} ({e}); retrying without schema")
            return _gemini_client.models.generate_content(model=model, contents=contents)
        raise


def _process_gemini(image_paths: list[str], prompt_extra: str = "") -> dict:
    """Call Google Gemini API (original implementation)."""
    _init_gemini()

    from google.genai.errors import ClientError
    from tenacity import (
        before_sleep_log,
        retry,
        retry_if_exception,
        stop_after_attempt,
        wait_exponential,
    )

    def is_retryable(e):
        return isinstance(e, ClientError) and (e.code == 429 or e.code >= 500)

    @retry(
        retry=retry_if_exception(is_retryable),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        stop=stop_after_attempt(2),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
    def _generate_with_retry(model, contents):
        return _make_gemini_generate(model, contents)

    if not _gemini_client:
        return _error_result("Gemini client not initialized")

    # Upload images. This sits inside a try because it is the first call that
    # touches the network: an auth failure here used to propagate out of the
    # backend instead of coming back as a result the review page can show.
    image_files = []
    try:
        for path in image_paths:
            img_file = _gemini_client.files.upload(file=path)
            logger.info(f"Uploaded to Gemini: {img_file.name}")
            image_files.append(img_file)
    except Exception as e:
        logger.error(f"[OCR] Gemini upload failed: {e}")
        return _error_result(f"Could not send the receipt to Gemini: {e}")

    # Build model list: primary + fallbacks, deduped
    models_to_try = list(
        dict.fromkeys([_gemini_model] + [m for m in _fallback_models if m != _gemini_model])
    )

    response = None
    last_error = None
    for i, model in enumerate(models_to_try):
        logger.info(f"Attempting Gemini OCR with model: {model}")
        try:
            response = _generate_with_retry(model, [RECEIPT_PROMPT + prompt_extra] + image_files)
            logger.info(f"✓ Gemini OCR success with: {model}")
            break
        except Exception as e:
            logger.warning(f"✗ Gemini model {model} failed: {e}")
            processing_log.model_failed(model, e, "extraction", models_to_try[i + 1 :])
            last_error = e

    if response is None:
        return _error_result(f"All Gemini models failed. Last: {last_error}")

    try:
        data = _extract_json(response.text)
        data["ocr_model"] = model
        return data
    except json.JSONDecodeError as e:
        logger.error(f"Gemini JSON parse error: {e}")
        return _error_result("Failed to parse Gemini response as JSON")


# ===========================================================================
# PUBLIC API  — called by the rest of the app
# ===========================================================================


def _dispatch(image_paths: list[str], prompt_extra: str = "") -> dict:
    """Route to the correct backend based on OCR_BACKEND env var."""
    backend = get_backend()

    # 1. Check Cache First (keyed by file hash)
    try:
        # Calculate aggregate hash for all images
        hasher = hashlib.md5()
        for path in sorted(image_paths):
            if os.path.exists(path):
                hasher.update(Path(path).read_bytes())
        # Prompt is part of the key: learned corrections must invalidate stale results
        hasher.update((RECEIPT_PROMPT + prompt_extra).encode())
        file_hash = hasher.hexdigest()
        cache_path = CACHE_DIR / f"{file_hash}.json"

        if cache_path.exists():
            logger.info(f"[OCR] Cache hit! Using cached results for {file_hash}")
            cached_data = json.loads(cache_path.read_text())
            cached_data["cached"] = True
            return dict(cached_data)
    except Exception as e:
        logger.warning(f"[OCR] Cache error (reading): {e}")

    # 2. Dispatch to AI if not cached
    if backend == "gemini":
        logger.info(f"OCR backend: GEMINI ({len(image_paths)} image(s))")
        result = _process_gemini(image_paths, prompt_extra)
    elif backend == "openrouter":
        model = os.getenv("OCR_MODEL") or "(OCR_MODEL unset)"
        logger.info(f"OCR backend: OPENROUTER ({model}) ({len(image_paths)} image(s))")
        result = _process_local(image_paths, prompt_extra)
    else:
        # Show specific model in logs for local backend
        model = os.getenv("OCR_MODEL", "llava:7b")
        logger.info(f"OCR backend: LOCAL ({model}) ({len(image_paths)} image(s))")
        result = _process_local(image_paths, prompt_extra)

    # 3. Save to Cache
    if result and not result.get("error"):
        try:
            cache_path.write_text(json.dumps(result))
            logger.info(f"[OCR] Saved result to cache: {file_hash}")
        except Exception as e:
            logger.warning(f"[OCR] Cache error (writing): {e}")

    return result


def process_receipt_image(image_paths: str | list[str], prompt_extra: str = "") -> dict:
    """
    Process one or more receipt images and extract structured data.
    Routes to local LLaVA or Gemini based on OCR_BACKEND env var.
    """
    if isinstance(image_paths, str):
        paths = [image_paths]
    else:
        paths = image_paths

    logger.info(f"=== Starting OCR for: {paths} (backend={get_backend()}) ===")

    try:
        increment_daily_usage()
    except Exception as e:
        logger.warning(f"Failed to increment usage: {e}")

    return _dispatch(paths, prompt_extra)


def _check_amazon_logo(pdf_path: str, result: dict) -> dict:
    """Helper to reclassify Amazon.com receipts based on the logo in the PDF."""
    store_name = (result.get("store_name") or "").lower()
    if "amazon" in store_name:
        import os
        import subprocess

        from pdf2image import convert_from_path

        try:
            images = convert_from_path(pdf_path, dpi=200, first_page=1, last_page=1)
            if images:
                img = images[0]
                w, h = img.size
                crop_box = (w // 2, 0, w, int(h * 0.2))
                cropped = img.crop(crop_box)
                temp_img = f"temp_crop_ocr_{os.getpid()}.png"
                cropped.save(temp_img)
                ocr_out = (
                    subprocess.run(
                        ["tesseract", temp_img, "stdout"], capture_output=True, text=True
                    )
                    .stdout.lower()
                    .replace("\n", " ")
                )
                if "whole foods" in ocr_out:
                    result["store_name"] = "Whole Foods Market"
                    logger.info("PDF Logo OCR overriding store_name to Whole Foods Market")
                elif "fresh" in ocr_out:
                    result["store_name"] = "Amazon Fresh"
                    logger.info("PDF Logo OCR overriding store_name to Amazon Fresh")
                if os.path.exists(temp_img):
                    os.remove(temp_img)
        except Exception as e:
            logger.warning(f"Error checking PDF logo: {e}")
    return result


def process_pdf_receipt(pdf_path: str, prompt_extra: str = "") -> dict:
    """Process PDF receipt by first trying deterministic parsing, then falling back to OCR."""

    # Fast-Path Extraction (pdfplumber)
    fast_result = parse_pdf_receipt(pdf_path)
    if fast_result:
        logger.info(f"✓ Fast-Path Extract Successful for {pdf_path}")
        return _check_amazon_logo(pdf_path, fast_result)

    # Fallback to Original OCR logic
    temp_images = []
    try:
        from pdf2image import convert_from_path

        logger.info(f"Processing PDF: {pdf_path}")
        images = convert_from_path(pdf_path, dpi=300)

        if not images:
            logger.error("No images extracted from PDF")
            return _error_result("No images extracted from PDF")

        base_name = pdf_path.replace(".pdf", "")
        for i, image in enumerate(images):
            temp_image = f"{base_name}_page{i + 1}.jpg"
            image.save(temp_image, "JPEG")
            temp_images.append(temp_image)
            logger.info(f"Saved temp page: {temp_image}")

        ocr_result = process_receipt_image(temp_images, prompt_extra)
        return _check_amazon_logo(pdf_path, ocr_result)

    except Exception as e:
        logger.error(f"PDF processing error: {e}")
        import traceback

        traceback.print_exc()
        return _error_result(str(e))

    finally:
        for temp_image in temp_images:
            if os.path.exists(temp_image):
                os.remove(temp_image)
                logger.info(f"Cleaned up temp image: {temp_image}")


def process_receipt_task(receipt_id: int, image_path: str, claimed: bool = False):
    """
    Background task: run OCR and update the database.
    Called from the upload endpoint via FastAPI BackgroundTasks.

    Only one caller may process a given receipt: unless the caller already holds
    the claim (claimed=True), this takes the pending -> processing transition
    itself and returns early if another path got there first.
    """
    from app.database import SessionLocal
    from app.models import Receipt, Store
    from app.services.receipt_claim import claim_receipt

    backend = get_backend()
    logger.info(f"Background OCR task started for receipt {receipt_id} (backend={backend})")
    log_token = processing_log.begin(receipt_id)
    db = SessionLocal()
    receipt = None
    try:
        if not claimed and not claim_receipt(db, receipt_id):
            logger.info(
                f"Receipt {receipt_id} is not pending (already claimed, or missing); skipping"
            )
            return

        receipt = db.query(Receipt).filter(Receipt.id == receipt_id).first()
        if not receipt:
            logger.error(f"Receipt {receipt_id} not found in background task")
            return

        processing_log.clear(receipt_id)
        file_ext = Path(image_path).suffix.lower()
        start_time = time.time()

        # Few-shot feedback: recent human corrections from the same kind of
        # input (image or PDF), scoped to this receipt's store when known
        # (reprocess), all stores otherwise (first pass)
        prompt_extra = ""
        try:
            from app.services.correction_service import (
                log_correction_usage,
                render_correction_block,
                select_corrections,
            )

            store_hint = receipt.store.name if receipt.store else None
            input_type = "pdf" if file_ext == ".pdf" else "image"
            rows, scope = select_corrections(db, store_hint, input_type=input_type)
            prompt_extra = render_correction_block(rows, scope, input_type)
            if prompt_extra:
                logger.info(
                    f"Injecting learned corrections into OCR prompt "
                    f"(store={store_hint}, input={input_type})"
                )
                # Logged before the call, not after: the model can fail or take
                # minutes, and what a receipt was prompted with is still the
                # answer either way.
                log_correction_usage(db, receipt.id, rows)
        except Exception as e:
            logger.warning(f"Could not build correction prompt: {e}")

        try:
            if file_ext == ".pdf":
                ocr_result = process_pdf_receipt(image_path, prompt_extra)
            else:
                ocr_result = process_receipt_image(image_path, prompt_extra)
        except Exception as e:
            logger.error(f"OCR error for receipt {receipt_id}: {e}")
            receipt.status = "failed"
            receipt.error_message = str(e)
            db.commit()
            return

        duration = time.time() - start_time
        logger.info(f"OCR finished for receipt {receipt_id} in {duration:.2f}s")

        if ocr_result.get("error"):
            receipt.status = "failed"
            receipt.error_message = ocr_result["error"]
            db.commit()
            return

        ocr_result["processing_time_seconds"] = round(duration, 2)
        backend_type = get_backend()
        ocr_result["ocr_backend"] = backend_type  # Tag which backend was used

        if "ocr_model" not in ocr_result:
            if backend_type == "gemini":
                ocr_result["ocr_model"] = gemini_model_label()
            else:
                ocr_result["ocr_model"] = os.getenv("OCR_MODEL", "qwen/qwen2.5-vl-7b")

        receipt.ocr_data = json.dumps(ocr_result)

        if ocr_result.get("total_amount"):
            receipt.total_amount = ocr_result["total_amount"]

        if ocr_result.get("purchase_date"):
            try:
                receipt.purchase_date = datetime.datetime.strptime(
                    ocr_result["purchase_date"], "%Y-%m-%d"
                )
            except Exception as e:
                logger.warning(
                    f"Failed to parse purchase_date '{ocr_result.get('purchase_date')}' "
                    f"from OCR results for receipt {receipt_id}: {e}"
                )

        if ocr_result.get("store_name"):
            from app.services.store_utils import normalize_store_name

            store_name = normalize_store_name(ocr_result["store_name"])
            store = db.query(Store).filter(Store.name == store_name).first()
            if not store:
                store = Store(name=store_name)
                db.add(store)
                db.commit()
                db.refresh(store)
            receipt.store_id = store.id

        if ocr_result.get("order_number"):
            # Check for existing receipt with this order_number to avoid UNIQUE constraint crash
            existing = (
                db.query(Receipt)
                .filter(
                    Receipt.order_number == ocr_result["order_number"], Receipt.id != receipt.id
                )
                .first()
            )
            if existing:
                logger.warning(
                    f"Order number {ocr_result['order_number']} already exists on receipt {existing.id}. "
                    f"Skipping order_number assignment for receipt {receipt_id}."
                )
            else:
                receipt.order_number = ocr_result["order_number"]

        # START ENRICHMENT: Local Match + AI Categorization
        try:
            from rapidfuzz import fuzz

            from app.models import Item, ReceiptItem
            from app.services import store_names
            from app.services.category_tagger import categorize_items_batch
            from app.services.item_matcher import normalize_item_name

            all_db_items = db.query(Item).all()
            unknown_items = []

            for item in ocr_result.get("items", []):
                item_name = item.get("name", "")
                if not item_name:
                    continue

                normalized = normalize_item_name(item_name)
                # Text this store has printed before names its item outright: it
                # survives renames and never ages out, unlike prompt lessons.
                exact_match = store_names.item_for(db, receipt.store_id, item_name) or next(
                    (it for it in all_db_items if it.normalized_name == normalized), None
                )

                best_match = exact_match
                best_score = 100 if exact_match else 0

                # Only fuzzy search if no exact match
                if not exact_match:
                    for db_item in all_db_items:
                        score = fuzz.token_sort_ratio(str(normalized), str(db_item.normalized_name))
                        if score > best_score:
                            best_score = int(score)
                            best_match = db_item

                # Feature 2 & 3: Auto-merge & History Overrides
                if best_match and best_score >= 95:
                    if item["name"] != best_match.name:
                        original_name = item["name"]
                        item["original_ocr_name"] = original_name
                        item["name"] = best_match.name
                        item["auto_merged"] = True
                        logger.info(
                            f"✨ Auto-merged OCR item '{original_name}' -> '{best_match.name}' "
                            f"(fuzzy score: {best_score})"
                        )

                    # Feature 1: Inherit Category
                    if best_match.category:
                        item["category"] = best_match.category.name

                    # Feature 3: Pull historical overrides (quantity, weight, units)
                    # Only apply if the current quantity is 1.0 (default),
                    # to avoid overwriting high-confidence quantities found by the PDF parser.
                    recent_entry = (
                        db.query(ReceiptItem)
                        .filter(ReceiptItem.item_id == best_match.id)
                        .order_by(ReceiptItem.id.desc())
                        .first()
                    )

                    if recent_entry and item.get("quantity", 1.0) == 1.0:
                        applied_history = False
                        if recent_entry.quantity and recent_entry.quantity != 1.0:
                            item["quantity"] = recent_entry.quantity
                            applied_history = True
                        if recent_entry.weight:
                            item["weight"] = recent_entry.weight
                            applied_history = True
                        if recent_entry.unit_type:
                            item["unit_type"] = recent_entry.unit_type
                            applied_history = True

                        if applied_history:
                            item["history_applied"] = True

                elif best_match and best_score >= 80:
                    # Fallback to manual suggestion
                    item["suggestion"] = {"id": best_match.id, "name": best_match.name}

                # Queue for Feature 1 (AI Batch Categorization) if not mapped above
                if not item.get("category"):
                    unknown_items.append(item)

            # Feature 1: Fast Batch AI categorization for completely new items
            if unknown_items:
                # Add delay to avoid immediate 429 exhaustion on free tier API
                time.sleep(1)
                names_to_categorize = [i["name"] for i in unknown_items]
                try:
                    category_map = categorize_items_batch(names_to_categorize)
                    for i in unknown_items:
                        i["category"] = category_map.get(i["name"], "Other")
                except Exception as ce:
                    logger.warning(
                        f"Batch AI categorization failed: {ce}. Falling back to 'Other'."
                    )
                    for i in unknown_items:
                        i["category"] = "Other"

            # Feature 4: USDA FoodData Central Enrichment (Branded Product Lookup)
            from app.services.fdc_service import fdc_service

            for item in ocr_result.get("items", []):
                # Skip if we already have a high-confidence local match
                if item.get("auto_merged"):
                    continue

                # Skip garbage OCR text (e.g. Amazon recommendation sections)
                item_name = item.get("name", "")
                if len(item_name) > 150:
                    logger.warning(
                        f"Skipping FDC for junk item name ({len(item_name)} chars): {item_name[:80]}..."
                    )
                    continue

                # Try FDC enrichment to get Brand, GTIN, and Canonical Description
                try:
                    fdc_data = fdc_service.enrich_item_data(item_name)
                    if fdc_data:
                        item["fdc_match"] = fdc_data
                        # If FDC category is more specific than "Other" or generic AI guess, override it
                        if fdc_data.get("category") and (
                            not item.get("category") or item.get("category") in ["Other", "General"]
                        ):
                            item["category"] = fdc_data["category"]
                        logger.info(
                            f"  ✨ USDA Match found for '{item_name}' -> '{fdc_data['description']}'"
                        )
                except Exception as e:
                    logger.warning(f"FDC enrichment failed for item '{item_name}': {e}")

            # Update DB with fully enriched data
            receipt.ocr_data = json.dumps(ocr_result)

        except Exception as e:
            logger.error(f"Post-OCR taxonomy enrichment failed: {e}")
        # END ENRICHMENT

        # Duplicate Detection
        from app.services.receipt_service import check_potential_duplicate

        duplicate_info = check_potential_duplicate(db, receipt)
        if duplicate_info:
            if "order number" in duplicate_info["message"].lower():
                logger.info(
                    f"⚠ Aborting processing. Receipt {receipt_id} is an exact Order ID duplicate."
                )
                receipt.status = "duplicate"
                receipt.error_message = duplicate_info["message"]
                db.commit()
                return

            ocr_result["duplicate_warning"] = duplicate_info
            receipt.ocr_data = json.dumps(ocr_result)
            logger.info(f"⚠ Receipt {receipt_id} flagged as potential duplicate")

        receipt.status = "completed"
        db.commit()
        logger.info(f"✓ Receipt {receipt_id} OCR complete ({get_backend()} backend)")

    except Exception as e:
        logger.error(f"Background task failed for receipt {receipt_id}: {e}")
        if receipt:
            try:
                receipt.status = "failed"
                receipt.error_message = f"System Error: {str(e)}"
                db.commit()
            except Exception:
                pass
    finally:
        db.close()
        processing_log.end(log_token)


# ===========================================================================
# TEXT-PASTE RECEIPT PROCESSING
# ===========================================================================

TEXT_PARSE_PROMPT = """You are given raw text copied from a grocery receipt or digital order confirmation.
Parse it into the same structured JSON format.
Output ONLY JSON. No markdown. No fences.

Fields:
- store_name: string
- purchase_date: YYYY-MM-DD
- total_amount: number
- subtotal: number
- tax: number
- items: list of {name, base_price, final_price, quantity, weight, unit_type, unit_price, is_bulk, discounts: [{amount, description}], fees: [{amount, description, type}]}

Rules:
1. base_price = The price BEFORE any discounts/savings (often shown as "Regular Price").
2. final_price = The price AFTER discounts. This is what the customer actually paid per line item.
3. unit_price = final_price / quantity (the price per single unit).
4. quantity = The number of units purchased (look for "Quantity: N" lines).
5. If a "Regular Price" is shown and differs from the line price, record a discount: amount = regular_price - final_price, description = the savings description.
6. Deposits/CRV = fees (type: "crv" or "deposit").
7. is_bulk = true only when the price is determined by weight.
8. CRITICAL: Extract EVERY single item. Do NOT skip or consolidate items.
9. Item names should be clean product descriptions, not price or quantity text.

Here is the receipt text:
"""


def _process_text_local(text: str, prompt_extra: str = "") -> dict:
    """Send pasted receipt text to local LLM for structured extraction."""
    client = _get_local_client()

    try:
        available = client.models.list()
        if available and available.data:
            model = available.data[0].id
        else:
            model = os.getenv("OCR_MODEL", "llava:7b")
    except Exception:
        model = os.getenv("OCR_MODEL", "llava:7b")

    full_prompt = TEXT_PARSE_PROMPT + prompt_extra + "\n\n" + text
    logger.info(f"[TEXT] Sending pasted receipt to local model: {model}")

    try:
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": full_prompt}],
            temperature=0.3,
            top_p=0.8,
            max_tokens=16384,
            presence_penalty=1.5,
        )
        raw = response.choices[0].message.content
        logger.info("[TEXT] Local model response received")
        data = _extract_json(raw)
        data["ocr_model"] = model
        return data
    except Exception as e:
        logger.error(f"[TEXT] Local AI error: {e}")
        return _error_result(str(e))


def _process_text_gemini(text: str, prompt_extra: str = "") -> dict:
    """Send pasted receipt text to Gemini for structured extraction."""
    _init_gemini()

    if not _gemini_client:
        return _error_result("Gemini client not initialized")

    full_prompt = TEXT_PARSE_PROMPT + prompt_extra + "\n\n" + text

    models_to_try = list(
        dict.fromkeys([_gemini_model] + [m for m in _fallback_models if m != _gemini_model])
    )

    response = None
    last_error: Exception | None = None
    used_model = _gemini_model
    for i, model in enumerate(models_to_try):
        logger.info(f"[TEXT] Attempting Gemini text parse with model: {model}")
        try:
            response = _make_gemini_generate(model, [full_prompt])
            used_model = model
            logger.info(f"✓ Gemini text parse success with: {model}")
            break
        except Exception as e:
            logger.warning(f"✗ Gemini model {model} failed: {e}")
            processing_log.model_failed(model, e, "extraction", models_to_try[i + 1 :])
            last_error = e

    if response is None:
        return _error_result(f"All Gemini models failed. Last: {last_error}")

    try:
        data = _extract_json(response.text)
        data["ocr_model"] = used_model
        return data
    except json.JSONDecodeError as e:
        logger.error(f"[TEXT] Gemini JSON parse error: {e}")
        return _error_result("Failed to parse Gemini response as JSON")


def process_text_receipt(text: str, prompt_extra: str = "") -> dict:
    """Process pasted receipt text through the active AI backend."""
    backend = get_backend()
    increment_daily_usage()
    logger.info(f"[TEXT] Processing pasted receipt ({len(text)} chars, backend={backend})")

    if backend == "gemini":
        result = _process_text_gemini(text, prompt_extra)
    else:
        result = _process_text_local(text, prompt_extra)

    result["ocr_backend"] = backend
    result["text_paste"] = True
    return result


def process_text_receipt_task(receipt_id: int, raw_text: str) -> None:
    """
    Background task: parse pasted receipt text via AI and update the database.
    Mirrors process_receipt_task() but uses text input instead of image OCR.
    """
    from app.database import SessionLocal
    from app.models import Receipt, Store

    backend = get_backend()
    logger.info(f"Background text-parse task started for receipt {receipt_id} (backend={backend})")
    log_token = processing_log.begin(receipt_id)
    processing_log.clear(receipt_id)
    db = SessionLocal()
    receipt: Receipt | None = None
    try:
        receipt = db.query(Receipt).filter(Receipt.id == receipt_id).first()
        if not receipt:
            logger.error(f"Receipt {receipt_id} not found in background task")
            return

        start_time = time.time()

        # Few-shot feedback: recent human corrections from pasted receipts only.
        # A pasted table fails differently from an image, so image lessons stay out.
        prompt_extra = ""
        try:
            from app.services.correction_service import (
                log_correction_usage,
                render_correction_block,
                select_corrections,
            )

            store_hint = receipt.store.name if receipt.store else None
            rows, scope = select_corrections(db, store_hint, input_type="paste")
            prompt_extra = render_correction_block(rows, scope, "paste")
            if prompt_extra:
                logger.info(
                    f"Injecting learned corrections into text-parse prompt "
                    f"(store={store_hint}, input=paste)"
                )
                log_correction_usage(db, receipt.id, rows)
        except Exception as e:
            logger.warning(f"Could not build correction prompt: {e}")

        try:
            ocr_result = process_text_receipt(raw_text, prompt_extra)
        except Exception as e:
            logger.error(f"Text parse error for receipt {receipt_id}: {e}")
            receipt.status = "failed"
            receipt.error_message = str(e)
            db.commit()
            return

        duration = time.time() - start_time
        logger.info(f"Text parse finished for receipt {receipt_id} in {duration:.2f}s")

        if ocr_result.get("error"):
            receipt.status = "failed"
            receipt.error_message = ocr_result["error"]
            db.commit()
            return

        ocr_result["processing_time_seconds"] = round(duration, 2)

        receipt.ocr_data = json.dumps(ocr_result)

        if ocr_result.get("total_amount"):
            receipt.total_amount = ocr_result["total_amount"]

        if ocr_result.get("purchase_date"):
            try:
                receipt.purchase_date = datetime.datetime.strptime(
                    ocr_result["purchase_date"], "%Y-%m-%d"
                )
            except Exception as e:
                logger.warning(
                    f"Failed to parse purchase_date '{ocr_result.get('purchase_date')}' "
                    f"from text-parse results for receipt {receipt_id}: {e}"
                )

        if ocr_result.get("store_name"):
            from app.services.store_utils import normalize_store_name

            store_name = normalize_store_name(ocr_result["store_name"])
            store = db.query(Store).filter(Store.name == store_name).first()
            if not store:
                store = Store(name=store_name)
                db.add(store)
                db.commit()
                db.refresh(store)
            receipt.store_id = store.id

        if ocr_result.get("order_number"):
            existing = (
                db.query(Receipt)
                .filter(
                    Receipt.order_number == ocr_result["order_number"], Receipt.id != receipt.id
                )
                .first()
            )
            if existing:
                logger.warning(
                    f"Order number {ocr_result['order_number']} already exists on receipt {existing.id}. "
                    f"Skipping order_number assignment for receipt {receipt_id}."
                )
            else:
                receipt.order_number = ocr_result["order_number"]

        # START ENRICHMENT: Local Match + AI Categorization (same as image pipeline)
        try:
            from rapidfuzz import fuzz

            from app.models import Item, ReceiptItem
            from app.services import store_names
            from app.services.category_tagger import categorize_items_batch
            from app.services.item_matcher import normalize_item_name

            all_db_items = db.query(Item).all()
            unknown_items: list[dict[str, Any]] = []

            for item in ocr_result.get("items", []):
                item_name = item.get("name", "")
                if not item_name:
                    continue

                normalized = normalize_item_name(item_name)
                # Text this store has printed before names its item outright: it
                # survives renames and never ages out, unlike prompt lessons.
                exact_match = store_names.item_for(db, receipt.store_id, item_name) or next(
                    (it for it in all_db_items if it.normalized_name == normalized), None
                )

                best_match = exact_match
                best_score = 100 if exact_match else 0

                if not exact_match:
                    for db_item in all_db_items:
                        score = fuzz.token_sort_ratio(str(normalized), str(db_item.normalized_name))
                        if score > best_score:
                            best_score = int(score)
                            best_match = db_item

                if best_match and best_score >= 95:
                    if item["name"] != best_match.name:
                        original_name = item["name"]
                        item["original_ocr_name"] = original_name
                        item["name"] = best_match.name
                        item["auto_merged"] = True
                        logger.info(
                            f"✨ Auto-merged text item '{original_name}' -> '{best_match.name}' "
                            f"(fuzzy score: {best_score})"
                        )

                    if best_match.category:
                        item["category"] = best_match.category.name

                    recent_entry = (
                        db.query(ReceiptItem)
                        .filter(ReceiptItem.item_id == best_match.id)
                        .order_by(ReceiptItem.id.desc())
                        .first()
                    )

                    if recent_entry and item.get("quantity", 1.0) == 1.0:
                        applied_history = False
                        if recent_entry.quantity and recent_entry.quantity != 1.0:
                            item["quantity"] = recent_entry.quantity
                            applied_history = True
                        if recent_entry.weight:
                            item["weight"] = recent_entry.weight
                            applied_history = True
                        if recent_entry.unit_type:
                            item["unit_type"] = recent_entry.unit_type
                            applied_history = True

                        if applied_history:
                            item["history_applied"] = True

                elif best_match and best_score >= 80:
                    item["suggestion"] = {"id": best_match.id, "name": best_match.name}

                if not item.get("category"):
                    unknown_items.append(item)

            if unknown_items:
                time.sleep(1)
                names_to_categorize = [i["name"] for i in unknown_items]
                try:
                    category_map = categorize_items_batch(names_to_categorize)
                    for i in unknown_items:
                        i["category"] = category_map.get(i["name"], "Other")
                except Exception as ce:
                    logger.warning(
                        f"Batch AI categorization failed: {ce}. Falling back to 'Other'."
                    )
                    for i in unknown_items:
                        i["category"] = "Other"

            # USDA enrichment
            from app.services.fdc_service import fdc_service

            for item in ocr_result.get("items", []):
                if item.get("auto_merged"):
                    continue
                item_name = item.get("name", "")
                if len(item_name) > 150:
                    continue
                try:
                    fdc_data = fdc_service.enrich_item_data(item_name)
                    if fdc_data:
                        item["fdc_match"] = fdc_data
                        if fdc_data.get("category") and (
                            not item.get("category") or item.get("category") in ["Other", "General"]
                        ):
                            item["category"] = fdc_data["category"]
                except Exception as e:
                    logger.warning(f"FDC enrichment failed for item '{item_name}': {e}")

            receipt.ocr_data = json.dumps(ocr_result)

        except Exception as e:
            logger.error(f"Post-parse taxonomy enrichment failed: {e}")
        # END ENRICHMENT

        # Duplicate Detection
        from app.services.receipt_service import check_potential_duplicate

        duplicate_info = check_potential_duplicate(db, receipt)
        if duplicate_info:
            if "order number" in duplicate_info["message"].lower():
                logger.info(
                    f"⚠ Aborting processing. Receipt {receipt_id} is an exact Order ID duplicate."
                )
                receipt.status = "duplicate"
                receipt.error_message = duplicate_info["message"]
                db.commit()
                return

            ocr_result["duplicate_warning"] = duplicate_info
            receipt.ocr_data = json.dumps(ocr_result)
            logger.info(f"⚠ Receipt {receipt_id} flagged as potential duplicate")

        receipt.status = "completed"
        db.commit()
        logger.info(f"✓ Receipt {receipt_id} text-parse complete ({backend} backend)")

    except Exception as e:
        logger.error(f"Background text-parse task failed for receipt {receipt_id}: {e}")
        if receipt:
            try:
                receipt.status = "failed"
                receipt.error_message = f"System Error: {str(e)}"
                db.commit()
            except Exception:
                pass
    finally:
        db.close()
        processing_log.end(log_token)
