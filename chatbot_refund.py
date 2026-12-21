#!/usr/bin/env python3
"""Chai Corner Café - Refund Chatbot (React Ink UI + Gemini).

Launches a NieR: Automata themed React Ink terminal UI and serves it from a
local Python backend. The backend:

  * reads the refund SOP from "Cafe refund SOP.pdf" (source of truth),
  * reuses refund.py's deterministic SOP evaluation logic,
  * talks to the Gemini API (primary: gemini-3.8-flash, fallback:
    gemini-3.5-flash-lite) with the API_KEY loaded from .env, and
  * appends every evaluated refund to refunds.json.

Run:
    ./refund_venv/bin/python chatbot_refund.py
"""

from __future__ import annotations

import argparse
import codecs
import hmac
import http.client
import json
import os
import random
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from refund import (  # noqa: E402  (local module, reuses SOP logic)
    Decision,
    RefundOutcome,
    RefundRequest,
    RuleResult,
    evaluate_refund,
    parse_amount,
    parse_date,
    parse_payment_method,
)

SOP_PDF = SCRIPT_DIR / "Cafe refund SOP.pdf"
ENV_FILE = SCRIPT_DIR / ".env"
UI_DIR = SCRIPT_DIR / "ink_chat"
DEFAULT_PRIMARY_MODEL = "gemini-3.8-flash"
DEFAULT_FALLBACK_MODEL = "gemini-3.5-flash-lite"
DEFAULT_MODEL = DEFAULT_PRIMARY_MODEL
DEFAULT_REFUNDS_FILE = SCRIPT_DIR / "refunds.json"
MAX_MESSAGE_CHARS = 6000
MAX_HISTORY_CONTENTS = 40
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
DEFAULT_MAX_RETRIES = 1
DEFAULT_RETRY_BASE_DELAY = 1.0
DEFAULT_RETRY_MAX_DELAY = 8.0
DEFAULT_RETRY_JITTER = 0.25
DEFAULT_REQUEST_TIMEOUT = 120.0


@dataclass(frozen=True)
class FailoverConfig:
    """Model and retry configuration shared by the backend and UI label."""

    primary_model: str = DEFAULT_PRIMARY_MODEL
    fallback_model: str | None = DEFAULT_FALLBACK_MODEL
    max_retries: int = DEFAULT_MAX_RETRIES
    base_delay: float = DEFAULT_RETRY_BASE_DELAY
    max_delay: float = DEFAULT_RETRY_MAX_DELAY
    jitter: float = DEFAULT_RETRY_JITTER
    timeout: float = DEFAULT_REQUEST_TIMEOUT

    @property
    def models(self) -> list[str]:
        result = [self.primary_model]
        if (
            self.fallback_model
            and self.fallback_model.strip()
            and self.fallback_model.strip() != self.primary_model
        ):
            result.append(self.fallback_model.strip())
        return result


def _env_number(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number.") from exc
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}.")
    return value


def load_failover_config(
    primary_model: str | None = None,
    fallback_model: str | None = None,
) -> FailoverConfig:
    """Read CLI/env configuration with CLI values taking precedence."""
    env_primary = (
        os.environ.get("GEMINI_PRIMARY_MODEL", "").strip()
        or os.environ.get("GEMINI_MODEL", "").strip()
    )
    primary = (primary_model or env_primary or DEFAULT_PRIMARY_MODEL).strip()
    if not primary:
        primary = DEFAULT_PRIMARY_MODEL

    if fallback_model is None:
        if "GEMINI_FALLBACK_MODEL" in os.environ:
            fallback: str | None = os.environ.get("GEMINI_FALLBACK_MODEL", "").strip()
            fallback = fallback or None
        else:
            fallback = DEFAULT_FALLBACK_MODEL
    else:
        fallback = fallback_model.strip() or None

    max_retries_raw = os.environ.get("GEMINI_MAX_RETRIES", "").strip()
    if max_retries_raw:
        try:
            max_retries = int(max_retries_raw)
        except ValueError as exc:
            raise ValueError("GEMINI_MAX_RETRIES must be an integer.") from exc
    else:
        max_retries = DEFAULT_MAX_RETRIES
    if max_retries < 0 or max_retries > 5:
        raise ValueError("GEMINI_MAX_RETRIES must be between 0 and 5.")

    return FailoverConfig(
        primary_model=primary,
        fallback_model=fallback,
        max_retries=max_retries,
        base_delay=_env_number(
            "GEMINI_RETRY_BASE_DELAY", DEFAULT_RETRY_BASE_DELAY
        ),
        max_delay=_env_number("GEMINI_RETRY_MAX_DELAY", DEFAULT_RETRY_MAX_DELAY),
        jitter=_env_number("GEMINI_RETRY_JITTER", DEFAULT_RETRY_JITTER),
        timeout=_env_number(
            "GEMINI_REQUEST_TIMEOUT", DEFAULT_REQUEST_TIMEOUT, minimum=1.0
        ),
    )


def retry_delay(
    config: FailoverConfig,
    attempt: int,
    error: "GeminiError | None" = None,
) -> float:
    """Bounded exponential backoff with jitter; honours Retry-After when sane."""
    base = config.base_delay * (2 ** max(0, attempt))
    if error is not None and error.retry_after is not None:
        base = max(base, error.retry_after)
    base = min(base, config.max_delay)
    if config.jitter <= 0:
        return max(0.0, base)
    jitter = base * config.jitter
    return max(0.0, min(config.max_delay, base + random.uniform(-jitter, jitter)))

# Fallback copy of the SOP, used only if the PDF cannot be read on this machine.
FALLBACK_SOP = """Chai Corner Café
Standard Operating Procedure: Customer Refunds

Purpose
This SOP tells staff when a customer gets a refund.

Refund rules
1. A refund is allowed only within 7 days of purchase.
2. The customer must show the bill.
3. Food or drink that has been opened gets no refund.
4. Refunds above ₹500 need manager approval.

Decision
If any of rules 1 to 3 fails: Reject.
If rules 1 to 3 pass and the amount is above ₹500: Ask manager.
Otherwise: Approve.
Refunds are paid back the same way the customer paid (cash or UPI).
"""

RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "reply": {"type": "STRING"},
        "action": {"type": "STRING", "enum": ["evaluate", "ask", "answer"]},
        "refund": {
            "type": "OBJECT",
            "properties": {
                "product": {"type": "STRING", "nullable": True},
                "customer_reason": {"type": "STRING", "nullable": True},
                "purchase_date": {"type": "STRING", "nullable": True},
                "request_date": {"type": "STRING", "nullable": True},
                "bill_shown": {"type": "BOOLEAN", "nullable": True},
                "opened": {"type": "BOOLEAN", "nullable": True},
                "amount": {"type": "NUMBER", "nullable": True},
                "payment_method": {"type": "STRING", "nullable": True},
            },
            "required": [
                "product",
                "customer_reason",
                "purchase_date",
                "request_date",
                "bill_shown",
                "opened",
                "amount",
                "payment_method",
            ],
        },
        "manager": {
            "type": "OBJECT",
            "properties": {
                "outcome": {
                    "type": "STRING",
                    "enum": [
                        "none",
                        "not_asked",
                        "pending",
                        "needs_info",
                        "approved",
                        "denied",
                    ],
                },
                "details": {"type": "STRING", "nullable": True},
                "requested_info": {"type": "STRING", "nullable": True},
                "evidence": {"type": "STRING", "nullable": True},
                "case_id": {"type": "STRING", "nullable": True},
            },
            "required": [
                "outcome",
                "details",
                "requested_info",
                "evidence",
                "case_id",
            ],
        },
    },
    "required": ["reply", "action", "refund", "manager"],
}


class GeminiError(Exception):
    """User-facing error raised for Gemini API failures."""

    def __init__(
        self,
        message: str,
        status: int | None = None,
        *,
        retryable: bool = False,
        kind: str = "permanent",
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.kind = kind
        self.retry_after = retry_after


def debug_log(title: str, body: str) -> None:
    if not os.environ.get("CHATBOT_DEBUG"):
        return
    try:
        path = Path("/tmp/opencode/refund_chatbot_debug.log")
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().isoformat(timespec="seconds")
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"\n=== {stamp} {title} ===\n{body}\n")
    except OSError:
        pass


def load_dotenv(path: Path) -> None:
    """Load KEY=VALUE pairs from .env without overriding existing env vars."""
    if not path.exists():
        return
    try:
        raw_lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw in raw_lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].strip()
        if key:
            os.environ.setdefault(key, value)


def load_sop_text() -> tuple[str, str]:
    """Extract SOP text from the PDF so it stays the source of truth.

    Returns (sop_text, source_label).
    """
    if SOP_PDF.exists():
        pdftotext = shutil.which("pdftotext")
        if pdftotext:
            try:
                proc = subprocess.run(
                    [pdftotext, str(SOP_PDF), "-"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    text = proc.stdout.replace("\f", "\n")
                    text = "\n".join(line.rstrip() for line in text.splitlines())
                    text = re.sub(r"\n{3,}", "\n\n", text).strip()
                    if text:
                        return text, SOP_PDF.name
            except (OSError, subprocess.SubprocessError):
                pass
        try:  # Optional fallback if pypdf happens to be installed.
            from pypdf import PdfReader  # type: ignore[import-not-found]

            reader = PdfReader(str(SOP_PDF))
            text = "\n".join((page.extract_text() or "") for page in reader.pages).strip()
            if text:
                return text, SOP_PDF.name
        except Exception:
            pass
    return FALLBACK_SOP.strip(), "embedded SOP fallback"


def format_inr(amount: Decimal) -> str:
    normalized = amount.normalize()
    if normalized == normalized.to_integral():
        return str(normalized.quantize(Decimal("1")))
    return format(normalized, "f")


def amount_to_json(amount: Decimal) -> int | float:
    value = float(amount)
    return int(value) if value.is_integer() else value


def payment_label(method: str) -> str:
    return "UPI" if method == "upi" else "cash"


def action_for(request: RefundRequest, outcome: Any) -> str:
    if outcome.decision == Decision.APPROVE:
        return (
            f"Issue refund of ₹{format_inr(request.amount)} via "
            f"{payment_label(request.payment_method)}."
        )
    if outcome.decision == Decision.ASK_MANAGER:
        return "Escalate to manager for approval before issuing refund."
    return "Do not issue a refund. Explain the reason to the customer."


def build_record(
    request: RefundRequest,
    outcome: Any,
    model: str,
    *,
    product: str | None = None,
    customer_reason: str | None = None,
) -> dict[str, Any]:
    now = datetime.now().astimezone()
    stamp = now.isoformat(timespec="seconds")
    record = {
        "id": f"RF-{now:%Y%m%d}-{uuid.uuid4().hex[:6].upper()}",
        "created_at": stamp,
        "purchase_date": request.purchase_date.isoformat(),
        "request_date": request.request_date.isoformat(),
        "days_since_purchase": (request.request_date - request.purchase_date).days,
        "bill_shown": request.has_bill,
        "opened": request.opened,
        "amount": amount_to_json(request.amount),
        "currency": "INR",
        "payment_method": request.payment_method,
        "product": product,
        "customer_reason": customer_reason,
        "decision": outcome.decision.value,
        "reasons": list(outcome.reasons),
        "checks": [
            {"passed": bool(check.ok), "message": check.message}
            for check in outcome.checks
        ],
        "action": action_for(request, outcome),
        "payment_note": outcome.refund_method_note,
        "sop_source": SOP_PDF.name,
        "model": model,
    }
    if outcome.decision == Decision.ASK_MANAGER:
        record["manager_review"] = {
            "status": "pending",
            "requested_at": stamp,
            "updated_at": stamp,
            "decided_at": None,
            "details": None,
            "requested_info": None,
            "notes": [],
        }
    return record


@dataclass(frozen=True)
class ProductEligibility:
    status: str  # eligible | ineligible | ambiguous | missing
    name: str | None
    reason: str


_ELIGIBLE_PRODUCT_PHRASES = {
    # Beverages
    "coffee", "espresso", "americano", "latte", "cappuccino", "mocha",
    "macchiato", "chai", "tea", "green tea", "masala chai", "iced tea",
    "iced coffee", "cold coffee", "hot chocolate", "cocoa", "juice",
    "smoothie", "milkshake", "shake", "lassi", "lemonade", "soda",
    "soft drink", "cold drink", "water", "mineral water", "beverage",
    "drink", "frappe", "frappuccino", "buttermilk", "filter coffee",
    # Food
    "sandwich", "burger", "cheeseburger", "pizza", "pasta", "noodles",
    "maggi", "fries", "wrap", "roll", "samosa", "pakora", "vada", "dosa",
    "idli", "uttapam", "poha", "paratha", "curry", "rice", "biryani",
    "soup", "salad", "cake", "cupcake", "muffin", "croissant", "pastry",
    "cookie", "biscuit", "brownie", "donut", "doughnut", "toast",
    "breakfast", "snack", "meal", "food", "sweet", "dessert", "chocolate",
    "ice cream", "paneer", "chicken", "egg", "omelette", "bread", "bakery",
    "confectionery", "momo", "momos", "chaat", "thali", "panini", "bagel",
}

_INELIGIBLE_PRODUCT_PHRASES = {
    # Cards and collectibles
    "pokemon card", "pokémon card", "trading card", "collectible card",
    "collectible", "baseball card", "playing card", "gift card", "sim card",
    "memory card", "credit card", "debit card", "card", "cards",
    # Electronics and gadgets
    "mobile phone", "phone", "smartphone", "cellphone", "iphone",
    "android phone", "laptop", "computer", "desktop", "tablet", "ipad",
    "headphone", "headphones", "earphone", "earphones", "earbud",
    "earbuds", "speaker", "charger", "cable", "camera", "television", "tv",
    "monitor", "keyboard", "mouse", "smartwatch", "watch", "electronics",
    "electronic", "gadget", "console", "playstation", "xbox", "nintendo",
    "drone", "printer", "router", "power bank", "hard disk", "usb",
    # Clothing and accessories
    "shirt", "t-shirt", "tshirt", "jeans", "pants", "trouser", "dress",
    "jacket", "shoes", "shoe", "sneaker", "sneakers", "sandals", "bag",
    "backpack", "wallet", "purse", "jewelry", "jewellery", "necklace",
    "ring", "bracelet", "perfume", "cosmetics", "makeup", "skincare",
    "sunglasses", "glasses", "umbrella",
    # Home, personal care, and other unrelated goods
    "furniture", "chair", "table", "sofa", "bed", "mattress", "lamp",
    "curtain", "carpet", "detergent", "cleaning", "soap", "shampoo",
    "toothpaste", "medicine", "vitamin", "supplement", "diaper", "toy",
    "lego", "puzzle", "board game", "book", "notebook", "pen", "pencil",
    "stationery", "software", "subscription", "ticket", "voucher",
    "flower", "plant", "pet food", "cigarette", "alcohol", "beer", "wine",
    "mug", "cup", "bottle", "tumbler", "container", "utensil", "cookware",
}

_AMBIGUOUS_PRODUCT_PHRASES = {
    "item", "product", "thing", "something", "stuff", "order", "purchase",
    "goods", "merchandise", "unknown", "misc", "miscellaneous", "object",
    "package", "parcel", "delivery", "my order", "the item", "the product",
}

_CONTAINER_PRODUCT_PHRASES = {
    "mug", "cup", "bottle", "tumbler", "container", "utensil", "cookware",
}

_PRODUCT_STOPWORDS = {
    "a", "an", "the", "my", "our", "this", "that", "some", "of", "for",
}


def _normalize_product_text(value: str) -> str:
    text = unicodedata.normalize("NFKD", value)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = text.lower().replace("’", "'").replace("'", "")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _product_tokens_match(tokens: list[str], phrase: str) -> bool:
    phrase_tokens = phrase.split()
    if not phrase_tokens:
        return False
    for index in range(len(tokens) - len(phrase_tokens) + 1):
        ok = True
        for offset, target in enumerate(phrase_tokens):
            token = tokens[index + offset]
            if token == target:
                continue
            if token == f"{target}s" or (token.endswith("s") and token[:-1] == target):
                continue
            ok = False
            break
        if ok:
            return True
    return False


def _matches_product_phrase(tokens: list[str], phrases: set[str]) -> bool:
    return any(_product_tokens_match(tokens, phrase) for phrase in phrases)


def classify_product(product: str | None) -> ProductEligibility:
    """Deterministically classify a product against the café's SOP scope.

    The SOP covers food and beverage products. Unknown products are never
    assumed eligible; they are treated as ambiguous and need clarification.
    """
    name = _optional_text(product)
    if not name:
        return ProductEligibility(
            "missing", None, "No product was identified for this refund."
        )
    normalized = _normalize_product_text(name)
    if not normalized:
        return ProductEligibility(
            "ambiguous", name, "The product name is not specific enough."
        )
    tokens = normalized.split()
    non_container_ineligible = _matches_product_phrase(
        tokens, _INELIGIBLE_PRODUCT_PHRASES - _CONTAINER_PRODUCT_PHRASES
    )
    if non_container_ineligible:
        return ProductEligibility(
            "ineligible",
            name,
            "This product is not a food or beverage item covered by the café's refund policy.",
        )
    eligible_match = _matches_product_phrase(tokens, _ELIGIBLE_PRODUCT_PHRASES)
    if _matches_product_phrase(tokens, _CONTAINER_PRODUCT_PHRASES):
        # "cup of coffee" / "bottle of water" are beverages; a mug or cup by
        # itself is merchandise and remains outside the food/drink scope.
        if eligible_match and " of " in f" {normalized} ":
            return ProductEligibility(
                "eligible", name, "The product is a café food or beverage item."
            )
        return ProductEligibility(
            "ineligible",
            name,
            "This product is not a food or beverage item covered by the café's refund policy.",
        )
    if _matches_product_phrase(tokens, _AMBIGUOUS_PRODUCT_PHRASES):
        return ProductEligibility(
            "ambiguous", name, "The product is too generic to determine policy scope."
        )
    if eligible_match:
        return ProductEligibility(
            "eligible", name, "The product is a café food or beverage item."
        )
    return ProductEligibility(
        "ambiguous",
        name,
        "The product is not clearly identifiable as a café food or beverage item.",
    )


def product_mentioned_in_message(product: str | None, message: str) -> bool:
    """Return True when the staff message explicitly names the product."""
    normalized_product = _normalize_product_text(product or "")
    product_tokens = [
        token
        for token in normalized_product.split()
        if token not in _PRODUCT_STOPWORDS
    ]
    if not product_tokens:
        return False
    message_tokens = _normalize_product_text(message or "").split()
    if _product_tokens_match(message_tokens, " ".join(product_tokens)):
        return True
    # Accept a shorter correction like "actually chai" when Gemini returns
    # the full product name "masala chai" (the head noun is the last token).
    return _product_tokens_match(message_tokens, product_tokens[-1])


@dataclass
class ExtractionResult:
    request: RefundRequest | None
    missing: list[str]
    invalid: list[str]
    draft: dict[str, Any]
    signature: tuple[str, ...] | None
    product: str | None = None
    product_status: str = "missing"
    product_reason: str = ""
    customer_reason: str | None = None


def _optional_text(value: Any) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def parse_extraction(raw: Any, today: date) -> ExtractionResult:
    """Validate Gemini's extracted refund fields against refund.py parsers."""
    if not isinstance(raw, dict):
        raw = {}

    missing: list[str] = []
    invalid: list[str] = []

    product = _optional_text(raw.get("product"))
    customer_reason = _optional_text(raw.get("customer_reason"))
    product_check = classify_product(product)
    purchase_raw = _optional_text(raw.get("purchase_date"))
    request_raw = _optional_text(raw.get("request_date"))
    bill = raw.get("bill_shown") if isinstance(raw.get("bill_shown"), bool) else None
    opened = raw.get("opened") if isinstance(raw.get("opened"), bool) else None
    payment_raw = _optional_text(raw.get("payment_method"))
    amount_raw = raw.get("amount")

    draft: dict[str, Any] = {
        "product": product,
        "customer_reason": customer_reason,
        "purchase_date": purchase_raw,
        "request_date": request_raw,
        "bill_shown": bill,
        "opened": opened,
        "amount": None,
        "payment_method": None,
    }

    purchase_date: date | None = None
    if purchase_raw is None:
        missing.append("purchase date (YYYY-MM-DD)")
    else:
        try:
            purchase_date = parse_date(purchase_raw)
        except argparse.ArgumentTypeError:
            invalid.append(f"purchase date '{purchase_raw}' is not YYYY-MM-DD")

    request_date = today
    if request_raw is not None:
        try:
            request_date = parse_date(request_raw)
        except argparse.ArgumentTypeError:
            invalid.append(f"request date '{request_raw}' is not YYYY-MM-DD")

    if bill is None:
        missing.append("whether the customer showed the bill (yes/no)")
    if opened is None:
        missing.append("whether the item was opened/consumed (yes/no)")

    payment_method: str | None = None
    if payment_raw is None:
        missing.append("payment method (cash or UPI)")
    else:
        try:
            payment_method = parse_payment_method(payment_raw)
            draft["payment_method"] = payment_method
        except argparse.ArgumentTypeError:
            invalid.append(f"payment method '{payment_raw}' must be cash or UPI")
            draft["payment_method"] = payment_raw.lower()

    amount: Decimal | None = None
    if amount_raw is None or (isinstance(amount_raw, str) and not amount_raw.strip()):
        missing.append("refund amount in INR")
    elif isinstance(amount_raw, bool):
        invalid.append("refund amount must be a number")
    else:
        try:
            amount = parse_amount(str(amount_raw))
            draft["amount"] = format_inr(amount)
        except argparse.ArgumentTypeError:
            invalid.append(f"refund amount '{amount_raw}' must be a non-negative number")
            draft["amount"] = str(amount_raw)

    draft["request_date"] = request_date.isoformat()

    request: RefundRequest | None = None
    signature: tuple[str, ...] | None = None
    if (
        not missing
        and not invalid
        and purchase_date is not None
        and bill is not None
        and opened is not None
        and amount is not None
        and payment_method is not None
    ):
        request = RefundRequest(
            purchase_date=purchase_date,
            request_date=request_date,
            has_bill=bill,
            opened=opened,
            amount=amount,
            payment_method=payment_method,
        )
        signature = (
            _normalize_product_text(product or ""),
            purchase_date.isoformat(),
            request_date.isoformat(),
            str(bill),
            str(opened),
            format_inr(amount),
            payment_method,
        )

    return ExtractionResult(
        request=request,
        missing=missing,
        invalid=invalid,
        draft=draft,
        signature=signature,
        product=product,
        product_status=product_check.status,
        product_reason=product_check.reason,
        customer_reason=customer_reason,
    )


@dataclass(frozen=True)
class ManagerReport:
    outcome: str  # none | not_asked | pending | needs_info | approved | denied | unclear
    details: str | None = None
    requested_info: str | None = None
    evidence: str | None = None


_CASE_ID_RE = re.compile(r"\bRF-\d{8}-[A-F0-9]{6}\b", re.IGNORECASE)
_MANAGER_WORD_RE = re.compile(r"\b(?:manager|supervisor)\b", re.IGNORECASE)
_APPROVAL_RE = re.compile(
    r"\b(?:approved|approves|authori[sz]ed|okay(?:ed)?|ok'?d|"
    r"said\s+(?:yes|ok(?:ay)?)|"
    r"gave\s+(?:the\s+)?(?:go[- ]?ahead|green[- ]?light|approval|permission)|"
    r"green[- ]?lit|signed\s+off|granted\s+(?:the\s+)?approval|"
    r"consented|accepted)\b",
    re.IGNORECASE,
)
_DENIAL_RE = re.compile(
    r"\b(?:denied|denies|declined|declines|refused|refuses|rejected|rejects|"
    r"said\s+no|won'?t\s+approve|will\s+not\s+approve|"
    r"didn'?t\s+approve|did\s+not\s+approve|doesn'?t\s+approve|"
    r"does\s+not\s+approve|cannot\s+approve|can'?t\s+approve|"
    r"refus(?:e|ed)\s+to\s+approve)\b",
    re.IGNORECASE,
)
_NEGATED_APPROVAL_RE = re.compile(
    r"\b(?:not|never|no)\s+(?:yet\s+)?approv(?:ed|e|al)\b|"
    r"\b(?:hasn'?t|haven'?t|didn'?t|doesn'?t|won'?t|wouldn'?t|couldn'?t|"
    r"can'?t|cannot|did\s+not|does\s+not|will\s+not|would\s+not|"
    r"could\s+not|can\s+not|has\s+not|have\s+not)\s+(?:yet\s+)?approv(?:ed|e)\b",
    re.IGNORECASE,
)
_FUTURE_DECISION_RE = re.compile(
    r"\b(?:will|would|shall|should|can|could|may|might|must|"
    r"needs?\s+to|has\s+to|have\s+to|going\s+to|plans?\s+to|"
    r"about\s+to|trying\s+to|wants?\s+to|hopes?\s+to)\s+"
    r"(?:be\s+)?(?:approv\w*|deny|denied|declin\w*|reject\w*|refus\w*)\b|"
    r"\b(?:ask|asked|asking|tell|told|telling)\s+(?:the\s+)?"
    r"(?:manager|supervisor)\s+to\s+approve\b|"
    r"\bagreed?\s+to\s+approve\b",
    re.IGNORECASE,
)
_NEEDS_INFO_RE = re.compile(
    r"\b(?:manager|supervisor)\b[^.!?]{0,70}\b(?:asked|asks|asking|wants?|"
    r"wanted|needs?|needed|requested|requests|would\s+like|requires?|"
    r"required|to\s+know)\b",
    re.IGNORECASE,
)
_NOT_ASKED_RE = re.compile(
    r"\b(?:not\s+(?:yet\s+)?asked|haven'?t\s+asked|have\s+not\s+asked|"
    r"didn'?t\s+ask|did\s+not\s+ask|not\s+asked\s+yet|"
    r"still\s+need\s+to\s+ask|need\s+to\s+ask|will\s+ask|"
    r"going\s+to\s+ask|plan(?:ning)?\s+to\s+ask|about\s+to\s+ask|"
    r"haven'?t\s+spoken\s+to|have\s+not\s+spoken\s+to|"
    r"not\s+spoken\s+to|haven'?t\s+contacted|have\s+not\s+contacted|"
    r"not\s+contacted|will\s+contact|going\s+to\s+contact)\b",
    re.IGNORECASE,
)
_PENDING_RE = re.compile(
    r"\b(?:waiting|still\s+waiting|waiting\s+for|no\s+response|no\s+word|"
    r"hasn'?t\s+(?:decided|responded|replied|returned|answered|approved)|"
    r"has\s+not\s+(?:decided|responded|replied|returned|answered|approved)|"
    r"not\s+yet\s+(?:decided|responded|replied|approved)|"
    r"will\s+(?:let\s+me\s+know|get\s+back|respond|decide|check)|"
    r"going\s+to\s+(?:check|let\s+me\s+know|respond)|"
    r"still\s+pending|pending|in\s+progress|"
    r"(?:manager|supervisor)\b[^.!?]{0,40}\b(?:checking|reviewing|"
    r"looking\s+into|considering|thinking\s+about)\b|"
    r"asked\s+(?:the\s+)?(?:manager|supervisor))\b",
    re.IGNORECASE,
)
_CUSTOMER_ATTRIBUTION_RE = re.compile(
    r"\b(?:customer|client|buyer|guest|friend|colleague|coworker|co-worker|"
    r"someone|somebody|people|person|guy|lady)\b[^.!?]{0,60}\b(?:said|says|"
    r"say|claimed|claims|claim|told|tells|mentioned|mentions|thinks|"
    r"thought|believes|believed|reported|reports|insisted|insists|assured|"
    r"assures)\b|"
    r"\b(?:he|she|they)\s+(?:said|says|say|told|claimed|claims|mentioned|"
    r"thinks|thought)\b",
    re.IGNORECASE,
)
_CUSTOMER_DECISION_RE = re.compile(
    r"\b(?:customer|client|buyer|guest)\b[^.!?]{0,40}\b(?:approv\w*|"
    r"deny|denied|declin\w*|refus\w*|reject\w*|agreed|consented|okay)\b",
    re.IGNORECASE,
)
_HEARSAY_RE = re.compile(
    r"\b(?:i\s+heard|heard\s+that|apparently|allegedly|rumou?r|word\s+is|"
    r"reportedly|supposedly)\b",
    re.IGNORECASE,
)
_UNCERTAINTY_RE = re.compile(
    r"\b(?:maybe|perhaps|probably|possibly|might|may|could|"
    r"i\s+think|i\s+guess|i\s+believe|not\s+sure|unsure|"
    r"suppose|supposedly|speculat\w*|hopefully|expect|expected|"
    r"seems?|likely|unlikely|apparently|allegedly|reportedly|"
    r"i\s+heard|heard\s+that|if|whether|unless)\b",
    re.IGNORECASE,
)
_QUESTION_START_RE = re.compile(
    r"^\s*(?:did|does|do|is|was|were|will|would|can|could|should|has|"
    r"have|had|any)\b",
    re.IGNORECASE,
)
_MANAGER_PRONOUN_ATTRIBUTION_RE = re.compile(
    r"\b(?:asked|spoke\s+to|talked\s+to|checked\s+with|contacted)\s+"
    r"(?:the\s+)?(?:manager|supervisor)\b[^.!?]{0,40}\b"
    r"(?:and\s+)?(?:he|she|they)\s+(?:said|says)\b",
    re.IGNORECASE,
)


def _verified_evidence(message: str, evidence: str | None) -> str | None:
    if not evidence:
        return None
    normalized_message = re.sub(r"\s+", " ", message.strip().lower())
    normalized_evidence = re.sub(r"\s+", " ", evidence.strip().lower())
    if len(normalized_evidence) < 3:
        return None
    if normalized_evidence in normalized_message:
        return evidence.strip()
    return None


def _split_sentences(message: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", message.strip())
    return [part.strip() for part in parts if part.strip()]


def parse_manager_report(message: str, raw: Any) -> ManagerReport:
    """Validate an extracted manager update against the staff's actual words.

    Gemini can extract structured fields, but Python only accepts an explicit,
    non-speculative report from the staff. Customer reasons, hearsay, guesses,
    questions, and future intentions never become manager approval or denial.
    """
    if not isinstance(raw, dict):
        raw = {}
    raw_outcome = str(raw.get("outcome") or "none").strip().lower()
    if raw_outcome not in {
        "none",
        "not_asked",
        "pending",
        "needs_info",
        "approved",
        "denied",
    }:
        raw_outcome = "none"
    raw_details = _optional_text(raw.get("details"))
    raw_requested_info = _optional_text(raw.get("requested_info"))
    evidence = _verified_evidence(message, _optional_text(raw.get("evidence")))
    details = _verified_evidence(message, raw_details)
    requested_info = _verified_evidence(message, raw_requested_info)
    snippet = message.strip()[:500] or None

    sentences = _split_sentences(message) or ([snippet] if snippet else [])
    overall_has_manager = bool(_MANAGER_WORD_RE.search(message))
    manager_seen = False

    trusted_approval = False
    trusted_denial = False
    untrusted_terminal = False
    not_asked = False
    needs_info = False
    pending = False

    for sentence in sentences:
        sentence_has_manager = bool(_MANAGER_WORD_RE.search(sentence))
        if sentence_has_manager:
            manager_seen = True
        has_decision = bool(
            _MANAGER_WORD_RE.search(sentence)
            or _APPROVAL_RE.search(sentence)
            or _DENIAL_RE.search(sentence)
            or _NEGATED_APPROVAL_RE.search(sentence)
            or _NOT_ASKED_RE.search(sentence)
            or _NEEDS_INFO_RE.search(sentence)
            or _PENDING_RE.search(sentence)
        )
        if not has_decision:
            continue

        terminal_actor = sentence_has_manager or (
            manager_seen
            and bool(re.match(r"^\s*(?:he|she|they)\b", sentence, re.IGNORECASE))
        )
        question = sentence.rstrip().endswith("?") or bool(
            _QUESTION_START_RE.search(sentence)
        )
        attribution = bool(_CUSTOMER_ATTRIBUTION_RE.search(sentence))
        if attribution and _MANAGER_PRONOUN_ATTRIBUTION_RE.search(sentence):
            attribution = False
        attribution = (
            attribution
            or bool(_CUSTOMER_DECISION_RE.search(sentence))
            or bool(_HEARSAY_RE.search(sentence))
        )
        uncertain = bool(_UNCERTAINTY_RE.search(sentence))
        future = bool(_FUTURE_DECISION_RE.search(sentence))
        negated_approval = bool(_NEGATED_APPROVAL_RE.search(sentence))
        has_yet = bool(re.search(r"\byet\b", sentence, re.IGNORECASE))
        approval_here = bool(_APPROVAL_RE.search(sentence)) and not negated_approval
        denial_here = bool(_DENIAL_RE.search(sentence))
        if negated_approval and has_yet:
            denial_here = False

        if question or attribution or uncertain:
            if terminal_actor:
                untrusted_terminal = True
            continue

        if future:
            if _NOT_ASKED_RE.search(sentence):
                not_asked = True
            elif _NEEDS_INFO_RE.search(sentence):
                needs_info = True
            else:
                pending = True
            continue

        if _NOT_ASKED_RE.search(sentence):
            not_asked = True
        if _NEEDS_INFO_RE.search(sentence):
            needs_info = True
        if _PENDING_RE.search(sentence) or negated_approval:
            pending = True
        if approval_here and terminal_actor:
            trusted_approval = True
        if denial_here and terminal_actor:
            trusted_denial = True

    terminal_details = details or evidence or snippet
    if trusted_approval and trusted_denial:
        return ManagerReport(
            "unclear", details=terminal_details, evidence=evidence
        )
    if trusted_denial:
        return ManagerReport(
            "denied",
            details=terminal_details,
            requested_info=requested_info,
            evidence=evidence or snippet,
        )
    if trusted_approval:
        return ManagerReport(
            "approved",
            details=terminal_details,
            requested_info=requested_info,
            evidence=evidence or snippet,
        )
    if untrusted_terminal:
        return ManagerReport(
            "unclear", details=terminal_details, evidence=evidence
        )
    if not_asked:
        return ManagerReport(
            "not_asked",
            details=terminal_details,
            requested_info=requested_info,
            evidence=evidence,
        )
    if needs_info:
        return ManagerReport(
            "needs_info",
            details=terminal_details,
            requested_info=requested_info or raw_requested_info,
            evidence=evidence,
        )
    if pending:
        return ManagerReport(
            "pending",
            details=terminal_details,
            requested_info=requested_info,
            evidence=evidence,
        )
    # Never accept LLM-invented approval/denial without explicit staff wording.
    if raw_outcome in {"approved", "denied"}:
        return ManagerReport(
            "unclear", details=terminal_details, evidence=evidence
        )
    if raw_outcome == "needs_info" and overall_has_manager:
        return ManagerReport(
            "needs_info",
            details=terminal_details,
            requested_info=requested_info or raw_requested_info,
            evidence=evidence,
        )
    if raw_outcome == "pending" and overall_has_manager:
        return ManagerReport(
            "pending",
            details=terminal_details,
            requested_info=requested_info,
            evidence=evidence,
        )
    if raw_outcome == "not_asked" and overall_has_manager:
        return ManagerReport(
            "not_asked",
            details=terminal_details,
            requested_info=requested_info,
            evidence=evidence,
        )
    return ManagerReport("none")


class RefundStore:
    """JSON log of evaluated refunds (refunds.json)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()

    def _load_unlocked(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"refunds": []}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"Could not read {self.path.name}: {exc}. Fix or move the file and retry."
            ) from exc
        if isinstance(data, list):
            return {"refunds": data}
        if isinstance(data, dict) and isinstance(data.get("refunds"), list):
            return data
        raise RuntimeError(
            f"{self.path.name} has an unexpected format (expected an object with a "
            "'refunds' list). Fix or move the file and retry."
        )

    def _write_unlocked(self, data: dict[str, Any]) -> None:
        tmp_path = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        tmp_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_path, self.path)

    def append(self, record: dict[str, Any]) -> None:
        with self.lock:
            data = self._load_unlocked()
            data["refunds"].append(record)
            data["updated_at"] = record["created_at"]
            self._write_unlocked(data)

    def records(self) -> list[dict[str, Any]]:
        """Return a snapshot of stored records without mutating the file."""
        with self.lock:
            data = self._load_unlocked()
            return [
                dict(record)
                for record in data["refunds"]
                if isinstance(record, dict)
            ]

    def update(
        self,
        record_id: str,
        updates: dict[str, Any] | Any,
    ) -> dict[str, Any]:
        """Atomically update an existing record in place, preserving its ID.

        ``updates`` may be a dict of changed fields or a callable that receives
        a copy of the existing record and returns the updated fields.
        """
        with self.lock:
            data = self._load_unlocked()
            for index, record in enumerate(data["refunds"]):
                if isinstance(record, dict) and record.get("id") == record_id:
                    changes = updates(dict(record)) if callable(updates) else updates
                    if not isinstance(changes, dict):
                        raise RuntimeError(
                            "Refund record update must produce a dictionary."
                        )
                    merged = dict(record)
                    merged.update(changes)
                    merged["id"] = record_id
                    if "created_at" in record:
                        merged["created_at"] = record["created_at"]
                    data["refunds"][index] = merged
                    data["updated_at"] = (
                        merged.get("updated_at")
                        or datetime.now().astimezone().isoformat(timespec="seconds")
                    )
                    self._write_unlocked(data)
                    return merged
            raise RuntimeError(
                f"Could not find refund record {record_id} in {self.path.name}."
            )


def build_system_instruction(
    sop_text: str,
    today: date,
    processed: list[str],
    pending_cases: list[dict[str, Any]] | None = None,
) -> str:
    processed_block = ""
    if processed:
        lines = "\n".join(f"- {item}" for item in processed[-8:])
        processed_block = (
            "\nCompleted refund cases in this session "
            "(do NOT re-evaluate these unless the staff supplies a NEW refund "
            "request or explicitly changes its details):\n"
            f"{lines}\n"
        )
    pending_block = ""
    if pending_cases:
        lines = []
        for case in pending_cases:
            lines.append(
                f"- {case.get('id')}: product={case.get('product')}, "
                f"amount=₹{case.get('amount')}, payment={case.get('payment_method')}, "
                f"status={case.get('manager_status', 'pending')}"
                + (
                    f", requested_info={case.get('requested_info')}"
                    if case.get("requested_info")
                    else ""
                )
            )
        pending_block = (
            "\nPending manager-approval cases in this session "
            "(follow-up messages may refer to one of these; do NOT treat them as "
            "new refund requests or completed verdicts):\n"
            + "\n".join(lines)
            + "\n"
        )
    return f"""You are "YoRHa", the refund-desk chatbot for Chai Corner Café.
Use ONLY the SOP below as the source of truth for every policy answer and refund
decision. If something is not covered by the SOP, say it is not covered and
suggest asking the manager; never invent policy.
Today's date is {today.isoformat()} ({today.strftime('%A')}). Resolve relative dates
against today.

SOP (source: Cafe refund SOP.pdf):
\"\"\"
{sop_text}
\"\"\"
{processed_block}{pending_block}
Your job:
1. Answer staff questions about the refund SOP clearly and briefly.
2. Collect one refund request at a time and extract it into `refund`:
   - product: the café food/drink item being refunded, or null
   - customer_reason: any reason the customer gave, or null
   - purchase_date: YYYY-MM-DD or null
   - request_date: YYYY-MM-DD; use today unless the staff specifies another request date
   - bill_shown: true/false or null (did the customer show the bill?)
   - opened: true/false or null (was the food/drink opened or consumed?)
   - amount: number in INR or null (strip ₹ and commas)
   - payment_method: "cash", "upi", or null (case-insensitive; other methods -> null)
3. Product scope: the café refund policy covers only food and beverage products.
   Identify the product before collecting other refund details. If the product is
   clearly outside that scope (for example cards, phones, or electronics), politely
   explain that it is not covered and do not ask for dates, bills, or payment
   details. If the product is missing or ambiguous, ask what product it is and do not
   ask other refund questions yet. Once a product is clearly outside scope, do not
   reconsider it merely because more purchase details are supplied; only a clear
   correction naming a different eligible product changes the scope.
4. Fill fields only from what the staff actually said. Never guess bill_shown or
   opened. Reasonable inferences are fine: "has the bill" -> bill_shown=true,
   "not opened"/"sealed" -> opened=false, "paid by UPI" -> payment_method="upi",
   "today" -> today's date. Do not ask for request_date because it defaults to today.
5. If an eligible product's details are missing, set action="ask" and ask for only
   the missing details in at most two short questions.
6. When ALL fields for an eligible product are known (request_date defaults to today),
   set action="evaluate". Keep `reply` to one short transition sentence such as
   "Checking that against the SOP." Do NOT state the final Approve/Reject/Ask manager
   verdict; the system computes and displays it from the SOP.
7. Manager follow-ups: extract the staff's report into `manager`:
   - outcome: "none" when no manager report is present; "not_asked" when staff have
     not asked the manager yet; "pending" when still waiting; "needs_info" when the
     manager asked for more information; "approved" only when staff explicitly
     report that the manager approved; "denied" only when staff explicitly report
     that the manager denied approval.
   - details: any manager comments/approval details or null.
   - requested_info: what the manager asked for, or null.
   - evidence: a short verbatim quote from the current staff message supporting the
     outcome, or null.
   - case_id: the referenced RF-... case ID if the staff mentioned one, else null.
   Never treat a customer's reason, a guess, a question, or speculation as manager
   approval. If staff are merely relaying a pending status, use "pending" or
   "not_asked" and do not set an approval outcome.
8. For policy questions, greetings, or anything that is not a refund to evaluate, set
   action="answer" (refund fields may be null) and answer briefly from the SOP.
9. When a new refund request starts, only include the new request's details; do not
   carry over details from a previously completed refund. When the staff completes or
   corrects the current request, include all current details. For a follow-up to a
   pending manager case, include any new customer reason or corrected details.
10. Keep replies concise (1-3 sentences), plain text, no Markdown tables or headings.
Always respond with JSON matching the provided schema."""


def _parse_model_json(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise
        parsed = json.loads(cleaned[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("Model response was not a JSON object")
    return parsed


def _gemini_error_detail(body: str) -> str:
    try:
        data = json.loads(body)
        message = data.get("error", {}).get("message", "")
        return str(message)[:300] if message else body[:300]
    except (json.JSONDecodeError, AttributeError):
        return body[:300]


class SSEParser:
    """Incremental parser for text/event-stream bytes.

    Network reads can split lines, events, or UTF-8 code points at any byte
    boundary, so all buffering happens here.
    """

    def __init__(self) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._line = ""
        self._skip_lf = False
        self._event_name = ""
        self._data_lines: list[str] = []

    def feed(self, chunk: bytes) -> list[dict[str, str]]:
        events: list[dict[str, str]] = []
        text = self._decoder.decode(chunk, final=False)
        self._consume_text(text, events)
        return events

    def finish(self) -> list[dict[str, str]]:
        events: list[dict[str, str]] = []
        tail = self._decoder.decode(b"", final=True)
        if tail:
            self._consume_text(tail, events)
        if self._line:
            self._handle_line(self._line, events)
            self._line = ""
        self._dispatch(events)
        return events

    def _consume_text(self, text: str, events: list[dict[str, str]]) -> None:
        for ch in text:
            if self._skip_lf:
                self._skip_lf = False
                if ch == "\n":
                    continue
            if ch == "\r":
                self._handle_line(self._line, events)
                self._line = ""
                self._skip_lf = True
            elif ch == "\n":
                self._handle_line(self._line, events)
                self._line = ""
            else:
                self._line += ch

    def _handle_line(self, line: str, events: list[dict[str, str]]) -> None:
        if line == "":
            self._dispatch(events)
            return
        if line.startswith(":"):
            return
        field, sep, value = line.partition(":")
        if sep and value.startswith(" "):
            value = value[1:]
        if field == "event":
            self._event_name = value
        elif field == "data":
            self._data_lines.append(value)

    def _dispatch(self, events: list[dict[str, str]]) -> None:
        if self._data_lines:
            events.append(
                {
                    "event": self._event_name or "message",
                    "data": "\n".join(self._data_lines),
                }
            )
        self._event_name = ""
        self._data_lines = []


_JSON_ESCAPES = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}
_HEX_DIGITS = set("0123456789abcdefABCDEF")


class _IncrementalJsonString:
    """Decodes the body of a JSON string one character at a time."""

    def __init__(self) -> None:
        self.closed = False
        self._escape = False
        self._unicode: str | None = None
        self._pending_high: int | None = None

    def _flush_pending_high(self) -> str:
        if self._pending_high is None:
            return ""
        self._pending_high = None
        return "\ufffd"

    def _emit_code_unit(self, code: int) -> str:
        if 0xD800 <= code <= 0xDBFF:
            prefix = self._flush_pending_high()
            self._pending_high = code
            return prefix
        if 0xDC00 <= code <= 0xDFFF:
            if self._pending_high is not None:
                high = self._pending_high
                self._pending_high = None
                codepoint = 0x10000 + ((high - 0xD800) << 10) + (code - 0xDC00)
                return chr(codepoint)
            return "\ufffd"
        prefix = self._flush_pending_high()
        return prefix + chr(code)

    def feed(self, ch: str) -> tuple[str, bool]:
        if self.closed:
            return "", True
        out = ""
        if self._unicode is not None:
            if ch in _HEX_DIGITS:
                self._unicode += ch
                if len(self._unicode) < 4:
                    return "", False
                code = int(self._unicode, 16)
                self._unicode = None
                return self._emit_code_unit(code), False
            # Malformed \u escape: emit a replacement and process ch normally.
            self._unicode = None
            out += self._flush_pending_high() + "\ufffd"
        if self._escape:
            self._escape = False
            if ch == "u":
                self._unicode = ""
                return out, False
            out += self._flush_pending_high() + _JSON_ESCAPES.get(ch, ch)
            return out, False
        if ch == "\\":
            self._escape = True
            return out, False
        if ch == '"':
            self.closed = True
            return out + self._flush_pending_high(), True
        return out + self._flush_pending_high() + ch, False


class ReplyStreamExtractor:
    """Incrementally extracts only the top-level ``reply`` JSON string.

    Tracks top-level keys so other fields, braces, and structured values are
    never emitted to the UI. Escapes and surrogate pairs may be split across
    arbitrary chunks.
    """

    def __init__(self) -> None:
        self._state = "seek_object"
        self._current_key = ""
        self._key_decoder: _IncrementalJsonString | None = None
        self._reply_decoder: _IncrementalJsonString | None = None
        self._string_escape = False
        self._container_stack: list[str] = []
        self._container_in_string = False
        self._container_escape = False
        self.found_reply = False
        self.reply_finished = False

    def feed(self, chunk: str) -> str:
        out: list[str] = []
        for ch in chunk:
            self._feed_char(ch, out)
        return "".join(out)

    def _feed_char(self, ch: str, out: list[str]) -> None:
        state = self._state
        if state == "done":
            return
        if state == "seek_object":
            if ch == "{":
                self._state = "key_or_end"
            return
        if state == "key_or_end":
            if ch.isspace() or ch == ",":
                return
            if ch == "}":
                self._state = "done"
                return
            if ch == '"':
                self._current_key = ""
                self._key_decoder = _IncrementalJsonString()
                self._state = "key"
            return
        if state == "key":
            assert self._key_decoder is not None
            decoded, closed = self._key_decoder.feed(ch)
            self._current_key += decoded
            if closed:
                self._key_decoder = None
                self._state = "colon"
            return
        if state == "colon":
            if ch.isspace():
                return
            if ch == ":":
                self._state = "value_start"
            return
        if state == "value_start":
            if ch.isspace():
                return
            if self._current_key == "reply":
                self.found_reply = True
                if ch == '"':
                    self._reply_decoder = _IncrementalJsonString()
                    self._state = "reply_string"
                elif ch in "{[":
                    self._start_container(ch)
                elif ch == "}":
                    self._state = "done"
                else:
                    self._state = "skip_primitive"
                return
            if ch == '"':
                self._string_escape = False
                self._state = "skip_string"
            elif ch in "{[":
                self._start_container(ch)
            elif ch == "}":
                self._state = "done"
            else:
                self._state = "skip_primitive"
            return
        if state == "reply_string":
            assert self._reply_decoder is not None
            decoded, closed = self._reply_decoder.feed(ch)
            if decoded:
                out.append(decoded)
            if closed:
                self._reply_decoder = None
                self.reply_finished = True
                self._state = "done"
            return
        if state == "skip_string":
            if self._string_escape:
                self._string_escape = False
            elif ch == "\\":
                self._string_escape = True
            elif ch == '"':
                self._state = "after_value"
            return
        if state == "skip_container":
            if self._container_in_string:
                if self._container_escape:
                    self._container_escape = False
                elif ch == "\\":
                    self._container_escape = True
                elif ch == '"':
                    self._container_in_string = False
                return
            if ch == '"':
                self._container_in_string = True
                self._container_escape = False
            elif ch in "{[":
                self._container_stack.append("}" if ch == "{" else "]")
            elif ch in "}]":
                if self._container_stack and ch == self._container_stack[-1]:
                    self._container_stack.pop()
                    if not self._container_stack:
                        self._state = "after_value"
                else:
                    self._state = "done"
            return
        if state == "skip_primitive":
            if ch == ",":
                self._state = "key_or_end"
            elif ch == "}":
                self._state = "done"
            elif ch.isspace():
                self._state = "after_value"
            return
        if state == "after_value":
            if ch.isspace():
                return
            if ch == ",":
                self._state = "key_or_end"
            elif ch == "}":
                self._state = "done"
            return

    def _start_container(self, ch: str) -> None:
        self._container_stack = ["}" if ch == "{" else "]"]
        self._container_in_string = False
        self._container_escape = False
        self._state = "skip_container"


def _gemini_request_data(
    system_instruction: str,
    contents: list[dict[str, Any]],
) -> bytes:
    payload = {
        "systemInstruction": {"parts": [{"text": system_instruction}]},
        "contents": contents,
        "generationConfig": {
            "temperature": 0.15,
            "responseMimeType": "application/json",
            "responseSchema": RESPONSE_SCHEMA,
        },
    }
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def stream_gemini(
    api_key: str,
    model: str,
    system_instruction: str,
    contents: list[dict[str, Any]],
    timeout: float = 120,
) -> Iterator[dict[str, Any]]:
    """Perform one Gemini structured-JSON SSE attempt.

    Yields {"type": "delta", "text": ...} for decoded reply text and finally
    {"type": "complete", "raw": <full model JSON>}. Retries and model failover
    are orchestrated by ChatService so partial output can be reset cleanly.
    """
    model_id = model.strip()
    if model_id.startswith("models/"):
        model_id = model_id[len("models/") :]
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{urllib.parse.quote(model_id, safe='')}:streamGenerateContent?alt=sse"
    )
    data = _gemini_request_data(system_instruction, contents)
    emitted_any = False

    def failure(
        message: str,
        *,
        retryable: bool = True,
        kind: str = "stream",
        status: int | None = None,
        retry_after: float | None = None,
    ) -> GeminiError:
        if emitted_any:
            return GeminiError(
                f"{message} The response above is incomplete and no refund was "
                "evaluated. Please try again.",
                status,
                retryable=retryable,
                kind=kind,
                retry_after=retry_after,
            )
        return GeminiError(
            message,
            status,
            retryable=retryable,
            kind=kind,
            retry_after=retry_after,
        )

    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
    )
    parser = SSEParser()
    extractor = ReplyStreamExtractor()
    raw_parts: list[str] = []
    finish_reason: str | None = None
    block_reason: str | None = None

    def handle_event(event: dict[str, str]) -> Iterator[dict[str, Any]]:
        nonlocal finish_reason, block_reason, emitted_any
        data_text = event.get("data", "")
        if not data_text.strip():
            return
        try:
            envelope = json.loads(data_text)
        except json.JSONDecodeError as exc:
            debug_log("Gemini invalid stream event", data_text)
            raise failure(
                "Gemini returned an invalid streaming response.",
                retryable=False,
                kind="invalid_stream",
            ) from exc
        if not isinstance(envelope, dict):
            raise failure(
                "Gemini returned an invalid streaming response.",
                retryable=False,
                kind="invalid_stream",
            )
        if "error" in envelope:
            error_obj = envelope.get("error")
            message = (
                error_obj.get("message", "")
                if isinstance(error_obj, dict)
                else str(error_obj)
            )
            debug_log("Gemini stream error event", data_text)
            raise failure(
                f"Gemini streaming error: {str(message)[:300] or 'unknown error'}.",
                kind="stream_error",
            )
        feedback = envelope.get("promptFeedback") or {}
        if isinstance(feedback, dict):
            reason = feedback.get("blockReason")
            if reason:
                block_reason = str(reason)
        candidates = envelope.get("candidates") or []
        if not isinstance(candidates, list) or not candidates:
            return
        candidate = candidates[0]
        if not isinstance(candidate, dict):
            return
        reason = candidate.get("finishReason")
        if reason:
            finish_reason = str(reason)
        parts = (candidate.get("content") or {}).get("parts") or []
        for part in parts:
            if not isinstance(part, dict) or part.get("thought"):
                continue
            text = part.get("text")
            if not isinstance(text, str) or not text:
                continue
            raw_parts.append(text)
            delta = extractor.feed(text)
            if delta:
                emitted_any = True
                yield {"type": "delta", "text": delta}

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            read_chunk = getattr(response, "read1", None) or response.read
            while True:
                chunk = read_chunk(4096)
                if not chunk:
                    break
                for event in parser.feed(chunk):
                    yield from handle_event(event)
            for event in parser.finish():
                yield from handle_event(event)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        detail = _gemini_error_detail(body)
        debug_log(f"Gemini HTTP {exc.code}", body)
        retry_after: float | None = None
        try:
            header = exc.headers.get("Retry-After") if exc.headers else None
            if header:
                retry_after = max(0.0, float(header))
        except (TypeError, ValueError):
            retry_after = None
        retryable = exc.code in RETRYABLE_STATUS
        if exc.code == 429:
            message = "Gemini rate limit reached (429)."
        elif exc.code in (401, 403):
            message = "Gemini rejected the API key. Check API_KEY in .env."
        elif exc.code == 404:
            message = f"Gemini model '{model_id}' is not available for this API key."
        elif retryable:
            message = f"Gemini is busy right now ({exc.code})."
        else:
            message = f"Gemini request failed ({exc.code}): {detail}"
        raise failure(
            message,
            retryable=retryable,
            kind="http",
            status=exc.code,
            retry_after=retry_after,
        ) from exc
    except TimeoutError as exc:
        debug_log("Gemini timeout", repr(exc))
        raise failure("Gemini timed out while streaming.", kind="timeout") from exc
    except urllib.error.URLError as exc:
        debug_log("Gemini network error", repr(exc))
        if isinstance(exc.reason, TimeoutError):
            raise failure("Gemini timed out while streaming.", kind="timeout") from exc
        raise failure(
            "Could not reach the Gemini API. Check your internet connection and retry.",
            kind="network",
        ) from exc
    except (OSError, http.client.HTTPException) as exc:
        debug_log("Gemini stream read error", repr(exc))
        raise failure(
            "The connection to Gemini was interrupted while streaming.",
            kind="network",
        ) from exc

    raw_text = "".join(raw_parts)
    if block_reason:
        raise failure(
            f"Gemini blocked the response ({block_reason}). Please rephrase and retry.",
            retryable=False,
            kind="blocked",
        )
    if not raw_text.strip():
        reason = finish_reason or block_reason or "empty stream"
        raise failure(
            f"Gemini returned an empty response (finish reason: {reason}).",
            kind="empty",
        )
    if finish_reason is None:
        raise failure(
            "Gemini's response stream ended before completion.", kind="truncated"
        )
    if finish_reason != "STOP":
        blocked_reasons = {
            "SAFETY",
            "RECITATION",
            "PROHIBITED_CONTENT",
            "BLOCKLIST",
            "SPII",
        }
        raise failure(
            "Gemini stopped before completing the response "
            f"(finish reason: {finish_reason}).",
            retryable=finish_reason not in blocked_reasons,
            kind="blocked" if finish_reason in blocked_reasons else "truncated",
        )
    yield {"type": "complete", "raw": raw_text}

def extract_case_id(message: str, raw: Any) -> str | None:
    """Return an explicit RF-... case ID mentioned by the staff message."""
    match = _CASE_ID_RE.search(message or "")
    if match:
        return match.group(0).upper()
    if isinstance(raw, dict):
        raw_id = _optional_text(raw.get("case_id"))
        if raw_id and _CASE_ID_RE.fullmatch(raw_id):
            if raw_id.upper() in (message or "").upper():
                return raw_id.upper()
    return None


def follow_up_reply(missing: list[str], invalid: list[str]) -> str:
    parts: list[str] = []
    if invalid:
        parts.append("I couldn't use: " + "; ".join(invalid) + ".")
    if missing:
        parts.append("Please provide: " + ", ".join(missing) + ".")
    return " ".join(parts) or "Please provide the missing refund details."


class ChatService:
    """Conversation + SOP evaluation service backing one chatbot session."""

    def __init__(
        self,
        api_key: str,
        model: str,
        sop_text: str,
        store: RefundStore,
        *,
        config: FailoverConfig | None = None,
    ) -> None:
        self.api_key = api_key
        self.config = config or FailoverConfig(
            primary_model=(model or DEFAULT_PRIMARY_MODEL).strip(),
            fallback_model=None,
        )
        self.models = self.config.models
        self.model = self.models[0]
        self.sop_text = sop_text
        self.store = store
        self.lock = threading.Lock()
        self.history: list[dict[str, Any]] = []
        self.pending_cases: dict[str, dict[str, Any]] = {}
        self.pending_by_signature: dict[tuple[str, ...], str] = {}
        self.terminal_cases: dict[str, dict[str, Any]] = {}
        self.terminal_by_signature: dict[tuple[str, ...], dict[str, Any]] = {}
        self.processed: list[str] = []
        self.ineligible_context: dict[str, Any] | None = None
        self._load_store_cases()

    # ---------- session / store helpers ----------

    def _record_signature(self, record: dict[str, Any]) -> tuple[str, ...] | None:
        try:
            product = _normalize_product_text(str(record.get("product") or ""))
            purchase = str(record.get("purchase_date") or "")
            request = str(record.get("request_date") or "")
            bill = str(bool(record.get("bill_shown")))
            opened = str(bool(record.get("opened")))
            amount_raw = record.get("amount")
            if amount_raw is None or not purchase or not request:
                return None
            amount = format_inr(parse_amount(str(amount_raw)))
            payment = str(record.get("payment_method") or "").lower()
            return (product, purchase, request, bill, opened, amount, payment)
        except (argparse.ArgumentTypeError, ValueError, TypeError):
            return None

    def _load_store_cases(self) -> None:
        try:
            records = self.store.records()
        except RuntimeError:
            records = []
        for record in records:
            record_id = record.get("id")
            if not isinstance(record_id, str) or not record_id:
                continue
            manager = (
                record.get("manager_review")
                if isinstance(record.get("manager_review"), dict)
                else {}
            )
            status = str(manager.get("status") or "").strip().lower()
            signature = self._record_signature(record)
            if (
                record.get("decision") == Decision.ASK_MANAGER.value
                and status not in {"approved", "denied"}
            ):
                self.pending_cases[record_id] = {
                    "id": record_id,
                    "signature": signature,
                    "product": record.get("product"),
                    "amount": record.get("amount"),
                    "payment_method": record.get("payment_method"),
                    "manager_status": status or "pending",
                    "requested_info": manager.get("requested_info"),
                    "record": dict(record),
                }
                if signature is not None:
                    self.pending_by_signature[signature] = record_id
            else:
                self.terminal_cases[record_id] = dict(record)
                if signature is not None:
                    self.terminal_by_signature[signature] = dict(record)
                if len(self.processed) < 20:
                    self.processed.append(
                        f"{record_id}: ₹{record.get('amount')} via "
                        f"{record.get('payment_method')}, purchased "
                        f"{record.get('purchase_date')} -> {record.get('decision')} "
                        f"({record.get('action')})"
                    )

    def _lookup_record(self, record_id: str) -> dict[str, Any] | None:
        try:
            for record in self.store.records():
                if record.get("id") == record_id:
                    return record
        except RuntimeError:
            return None
        return None

    def _pending_summaries(self) -> list[dict[str, Any]]:
        summaries: list[dict[str, Any]] = []
        for case in self.pending_cases.values():
            record = case.get("record") or {}
            manager = (
                record.get("manager_review")
                if isinstance(record.get("manager_review"), dict)
                else {}
            )
            summaries.append(
                {
                    "id": case.get("id"),
                    "product": case.get("product"),
                    "amount": case.get("amount"),
                    "payment_method": case.get("payment_method"),
                    "manager_status": case.get("manager_status", "pending"),
                    "requested_info": case.get("requested_info")
                    or manager.get("requested_info"),
                }
            )
        return summaries

    def reset(self) -> None:
        with self.lock:
            self.history = []
            self.processed = []
            self.ineligible_context = None
            self.pending_cases = {}
            self.pending_by_signature = {}
            self.terminal_cases = {}
            self.terminal_by_signature = {}
            self._load_store_cases()

    def _build_turn(
        self, message: str
    ) -> tuple[date, str, list[dict[str, Any]]]:
        today = date.today()
        system_instruction = build_system_instruction(
            self.sop_text,
            today,
            self.processed,
            self._pending_summaries(),
        )
        contents = list(self.history) + [
            {"role": "user", "parts": [{"text": message}]}
        ]
        return today, system_instruction, contents

    def _append_history(
        self,
        message: str,
        parsed: dict[str, Any],
        reply: str,
        action: str,
        note: str | None = None,
    ) -> None:
        history_payload = dict(parsed) if isinstance(parsed, dict) else {}
        history_payload["reply"] = reply
        history_payload["action"] = action
        model_text = json.dumps(history_payload, ensure_ascii=False)
        if note:
            model_text += f"\n[SYSTEM RECORD: {note}]"
        self.history.append({"role": "user", "parts": [{"text": message}]})
        self.history.append({"role": "model", "parts": [{"text": model_text}]})
        if len(self.history) > MAX_HISTORY_CONTENTS:
            self.history = self.history[-MAX_HISTORY_CONTENTS:]

    # ---------- product eligibility ----------

    @staticmethod
    def _same_product(left: str | None, right: str | None) -> bool:
        return _normalize_product_text(left or "") == _normalize_product_text(
            right or ""
        )

    @staticmethod
    def _merge_drafts(
        base: dict[str, Any],
        new: dict[str, Any],
        *,
        keep_product: str | None = None,
    ) -> dict[str, Any]:
        merged = dict(base)
        for key, value in new.items():
            if value is None:
                continue
            if key == "product" and keep_product is not None:
                continue
            if key == "request_date" and not value:
                continue
            merged[key] = value
        if keep_product is not None:
            merged["product"] = keep_product
        return merged

    @staticmethod
    def _has_refund_details(extraction: ExtractionResult) -> bool:
        draft = extraction.draft or {}
        for key in (
            "product",
            "customer_reason",
            "purchase_date",
            "bill_shown",
            "opened",
            "amount",
            "payment_method",
        ):
            value = draft.get(key)
            if value is not None and value != "":
                return True
        return False

    @staticmethod
    def _ineligible_reply(product: str | None) -> str:
        name = product or "that item"
        return (
            f"Sorry, {name} is not a food or beverage item, so it is not covered "
            "by the café's refund policy."
        )

    @staticmethod
    def _clarification_reply(check: ProductEligibility) -> str:
        if check.status == "missing":
            return (
                "Which food or drink item is this refund for? The café's refund "
                "policy only covers food and beverage items."
            )
        return (
            f"Could you clarify exactly which food or drink item '{check.name}' "
            "refers to? The café's refund policy only covers food and beverage items."
        )

    # ---------- manager follow-ups ----------

    def _resolve_pending_case(
        self,
        message: str,
        case_id: str | None,
        extraction: ExtractionResult,
    ) -> tuple[str | None, bool]:
        if case_id:
            if case_id in self.pending_cases:
                return case_id, False
            return None, False
        if not self.pending_cases:
            return None, False
        if len(self.pending_cases) == 1:
            return next(iter(self.pending_cases)), False
        matches: list[str] = []
        for pending_id, case in self.pending_cases.items():
            product = case.get("product")
            if product and product_mentioned_in_message(product, message):
                matches.append(pending_id)
                continue
            amount = case.get("amount")
            if amount is not None and str(amount) in message:
                matches.append(pending_id)
        if len(matches) == 1:
            return matches[0], False
        if extraction.product:
            product_matches = [
                pending_id
                for pending_id, case in self.pending_cases.items()
                if case.get("product")
                and self._same_product(case.get("product"), extraction.product)
            ]
            if len(product_matches) == 1:
                return product_matches[0], False
        return None, True

    def _case_result(
        self,
        message: str,
        parsed: dict[str, Any],
        reply: str,
        *,
        action: str,
        draft: dict[str, Any],
        evaluation: dict[str, Any] | None,
        model_used: str,
        note: str | None = None,
    ) -> dict[str, Any]:
        self._append_history(message, parsed, reply, action, note)
        return {
            "reply": reply,
            "action": action,
            "draft": draft,
            "evaluation": evaluation,
            "model": model_used,
        }

    def _apply_manager_update(
        self,
        pending_id: str,
        report: ManagerReport,
        message: str,
        parsed: dict[str, Any],
        extraction: ExtractionResult,
        model_used: str,
    ) -> dict[str, Any]:
        entry = self.pending_cases.get(pending_id) or {}
        record = self._lookup_record(pending_id) or entry.get("record")
        if not isinstance(record, dict):
            raise GeminiError(
                f"Could not find pending refund case {pending_id} in "
                f"{self.store.path.name}."
            )
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        manager_review = (
            dict(record.get("manager_review"))
            if isinstance(record.get("manager_review"), dict)
            else {}
        )
        manager_review.setdefault("status", "pending")
        manager_review.setdefault("requested_at", record.get("created_at"))
        manager_review.setdefault("decided_at", None)
        manager_review.setdefault("details", None)
        manager_review.setdefault("requested_info", None)
        manager_review.setdefault("notes", [])

        if report.outcome in {"pending", "not_asked", "needs_info", "unclear"}:
            if report.outcome != "unclear":
                manager_review["status"] = "pending"
                manager_review["last_outcome"] = report.outcome
                manager_review["updated_at"] = now
                if report.details:
                    manager_review["details"] = report.details
                if report.evidence:
                    manager_review["evidence"] = report.evidence
                if report.outcome == "needs_info":
                    manager_review["requested_info"] = (
                        report.requested_info or report.details
                    )
                notes = list(manager_review.get("notes") or [])
                notes.append(
                    {
                        "at": now,
                        "outcome": report.outcome,
                        "details": report.details,
                        "requested_info": report.requested_info,
                        "evidence": report.evidence,
                    }
                )
                manager_review["notes"] = notes[-20:]
                updated = self.store.update(
                    pending_id,
                    {
                        "manager_review": manager_review,
                        "updated_at": now,
                    },
                )
                entry["record"] = updated
                entry["manager_status"] = "pending"
                entry["requested_info"] = manager_review.get("requested_info")
                self.pending_cases[pending_id] = entry
            if report.outcome == "needs_info":
                requested = (
                    report.requested_info
                    or report.details
                    or "more information"
                )
                reply = (
                    f"Case {pending_id} remains pending manager approval. "
                    f"The manager requested: {requested}."
                )
            elif report.outcome == "not_asked":
                reply = (
                    f"Case {pending_id} remains pending; the manager has not been "
                    "asked yet."
                )
            elif report.outcome == "pending":
                reply = f"Case {pending_id} remains pending manager approval."
            else:
                reply = (
                    f"I could not confirm a clear manager decision for {pending_id}. "
                    "The case remains pending; please report explicitly whether the "
                    "manager approved or denied it."
                )
            note = f"Manager follow-up for {pending_id}: {report.outcome}; case remains pending."
            return self._case_result(
                message,
                parsed,
                reply,
                action="answer",
                draft=extraction.draft,
                evaluation=None,
                model_used=model_used,
                note=note,
            )

        # Terminal manager decision: approved or denied.
        current_manager = (
            record.get("manager_review")
            if isinstance(record.get("manager_review"), dict)
            else {}
        )
        if record.get("decision") != Decision.ASK_MANAGER.value or str(
            current_manager.get("status") or ""
        ).lower() in {"approved", "denied"}:
            reply = (
                f"Case {pending_id} is already finalized as "
                f"{record.get('decision')}. No changes were made."
            )
            return self._case_result(
                message,
                parsed,
                reply,
                action="answer",
                draft=extraction.draft,
                evaluation=None,
                model_used=model_used,
                note=f"Ignored duplicate manager update for terminal case {pending_id}.",
            )

        def apply_decision(stored: dict[str, Any]) -> dict[str, Any]:
            stored_manager = (
                dict(stored.get("manager_review"))
                if isinstance(stored.get("manager_review"), dict)
                else {}
            )
            stored_manager.setdefault("requested_at", stored.get("created_at"))
            stored_manager.setdefault("notes", [])
            request = RefundRequest(
                purchase_date=parse_date(str(stored["purchase_date"])),
                request_date=parse_date(
                    str(stored.get("request_date") or stored["purchase_date"])
                ),
                has_bill=bool(stored.get("bill_shown")),
                opened=bool(stored.get("opened")),
                amount=parse_amount(str(stored.get("amount"))),
                payment_method=parse_payment_method(
                    str(stored.get("payment_method"))
                ),
            )
            recomputed = evaluate_refund(request)
            checks = [
                {"passed": bool(check.ok), "message": check.message}
                for check in recomputed.checks
            ]
            reasons = list(stored.get("reasons") or [])
            blocked = False

            if report.outcome == "approved":
                if recomputed.decision == Decision.ASK_MANAGER:
                    decision = Decision.APPROVE.value
                    for check in checks:
                        if "manager" in str(check.get("message", "")).lower():
                            check["passed"] = True
                            check["message"] = "Manager approved the refund."
                    reasons = [
                        reason
                        for reason in reasons
                        if "needs manager approval" not in str(reason).lower()
                    ]
                    reasons.append("Manager approved the refund.")
                    action = (
                        f"Issue refund of ₹{format_inr(request.amount)} via "
                        f"{payment_label(request.payment_method)}."
                    )
                    payment_note = recomputed.refund_method_note
                    status = "approved"
                else:
                    # Manager approval satisfies only rule 4. It must never
                    # override a failed rule 1, 2, or 3.
                    decision = Decision.REJECT.value
                    reasons = list(recomputed.reasons)
                    reasons.append(
                        "Manager approval cannot override failed SOP rules 1-3."
                    )
                    action = (
                        "Do not issue a refund. Explain the reason to the customer."
                    )
                    payment_note = "No refund will be issued."
                    status = "approved"
                    blocked = True
            else:
                decision = Decision.REJECT.value
                for check in checks:
                    if "manager" in str(check.get("message", "")).lower():
                        check["passed"] = False
                        check["message"] = "Manager denied approval for the refund."
                reasons = reasons + ["Manager denied the refund request."]
                action = "Do not issue a refund. Explain the reason to the customer."
                payment_note = "No refund will be issued."
                status = "denied"

            details = (
                report.details
                or report.evidence
                or message.strip()[:500]
                or None
            )
            stored_manager.update(
                {
                    "status": status,
                    "updated_at": now,
                    "decided_at": now,
                    "details": details,
                    "evidence": report.evidence,
                    "last_outcome": report.outcome,
                    "sop_override_blocked": blocked,
                }
            )
            if status == "approved":
                stored_manager["approved_at"] = now
            if status == "denied":
                stored_manager["denied_at"] = now
            notes = list(stored_manager.get("notes") or [])
            notes.append(
                {
                    "at": now,
                    "outcome": report.outcome,
                    "details": details,
                    "evidence": report.evidence,
                    "sop_override_blocked": blocked,
                }
            )
            stored_manager["notes"] = notes[-20:]
            return {
                "decision": decision,
                "reasons": reasons,
                "checks": checks,
                "action": action,
                "payment_note": payment_note,
                "manager_review": stored_manager,
                "updated_at": now,
            }

        updated = self.store.update(pending_id, apply_decision)
        updated_manager = (
            updated.get("manager_review")
            if isinstance(updated.get("manager_review"), dict)
            else {}
        )
        signature = entry.get("signature")
        self.pending_cases.pop(pending_id, None)
        if signature is not None and self.pending_by_signature.get(signature) == pending_id:
            self.pending_by_signature.pop(signature, None)
        self.terminal_cases[pending_id] = updated
        if signature is not None:
            self.terminal_by_signature[signature] = updated
        self.processed.append(
            f"{pending_id}: ₹{updated.get('amount')} via "
            f"{updated.get('payment_method')}, purchased {updated.get('purchase_date')} "
            f"-> {updated.get('decision')} ({updated.get('action')})"
        )

        if report.outcome == "approved" and updated_manager.get(
            "sop_override_blocked"
        ):
            reply = (
                f"Manager approval was recorded for {pending_id}, but it cannot "
                "override failed SOP rules; the refund remains rejected."
            )
        elif report.outcome == "approved":
            reply = (
                f"Manager approval recorded for {pending_id}. The refund of "
                f"₹{updated.get('amount')} via {updated.get('payment_method')} "
                "is approved."
            )
        else:
            reply = (
                f"Manager denied approval for {pending_id}. The refund is "
                "rejected; do not issue a refund."
            )
        return self._case_result(
            message,
            parsed,
            reply,
            action="evaluate",
            draft=extraction.draft,
            evaluation=updated,
            model_used=model_used,
            note=(
                f"Manager update applied to existing case {pending_id}. "
                f"Decision: {updated.get('decision')}."
            ),
        )

    # ---------- turn finalization ----------

    def _finalize_turn(
        self,
        message: str,
        parsed: dict[str, Any],
        today: date,
        model_used: str | None = None,
    ) -> dict[str, Any]:
        model_for_record = model_used or self.model
        raw_reply = parsed.get("reply")
        reply = raw_reply.strip() if isinstance(raw_reply, str) else ""
        action = (
            parsed.get("action") if isinstance(parsed.get("action"), str) else "ask"
        )
        if action not in {"evaluate", "ask", "answer"}:
            action = "ask"

        extraction = parse_extraction(parsed.get("refund"), today)
        manager_raw = parsed.get("manager")
        report = parse_manager_report(message, manager_raw)
        case_id = extract_case_id(message, manager_raw)

        # ---------- pending/terminal manager follow-ups ----------
        if report.outcome != "none":
            pending_id, ambiguous = self._resolve_pending_case(
                message, case_id, extraction
            )
            if pending_id is not None:
                return self._apply_manager_update(
                    pending_id,
                    report,
                    message,
                    parsed,
                    extraction,
                    model_for_record,
                )
            if ambiguous:
                ids = ", ".join(sorted(self.pending_cases))
                reply = (
                    f"Multiple manager cases are pending ({ids}). Please include "
                    "the RF-... case ID so I can update the right one."
                )
                return self._case_result(
                    message,
                    parsed,
                    reply,
                    action="answer",
                    draft=extraction.draft,
                    evaluation=None,
                    model_used=model_for_record,
                    note="Manager update needs a case ID; no record changed.",
                )
            if case_id:
                terminal = self.terminal_cases.get(case_id) or self._lookup_record(
                    case_id
                )
                if terminal is not None:
                    reply = (
                        f"Case {case_id} is already finalized as "
                        f"{terminal.get('decision')}. No changes were made."
                    )
                    self.terminal_cases[case_id] = terminal
                else:
                    reply = (
                        f"I could not find a pending manager case with ID {case_id}."
                    )
                return self._case_result(
                    message,
                    parsed,
                    reply,
                    action="answer",
                    draft=extraction.draft,
                    evaluation=None,
                    model_used=model_for_record,
                    note=f"Manager update ignored for unknown/terminal case {case_id}.",
                )
            if report.outcome in {"approved", "denied"}:
                if self.terminal_cases:
                    last_id = next(reversed(self.terminal_cases))
                    last_record = self.terminal_cases[last_id]
                    reply = (
                        f"There is no pending manager case. Case {last_id} is "
                        f"already finalized as {last_record.get('decision')}."
                    )
                else:
                    reply = "There is no pending manager-approval case to update."
                return self._case_result(
                    message,
                    parsed,
                    reply,
                    action="answer",
                    draft=extraction.draft,
                    evaluation=None,
                    model_used=model_for_record,
                    note="Manager terminal report ignored: no pending case.",
                )

        # ---------- product eligibility gate ----------
        refund_related = (
            action in {"evaluate", "ask"}
            or extraction.product is not None
            or self._has_refund_details(extraction)
        )

        if self.ineligible_context is not None:
            existing_product = self.ineligible_context.get("product")
            new_product = extraction.product
            corrected = bool(
                new_product
                and not self._same_product(new_product, existing_product)
                and product_mentioned_in_message(new_product, message)
            )
            if corrected:
                old_draft = self.ineligible_context.get("draft") or {}
                merged_raw = self._merge_drafts(old_draft, extraction.draft)
                merged_raw["product"] = new_product
                self.ineligible_context = None
                extraction = parse_extraction(merged_raw, today)
                if extraction.request is not None and action in {"evaluate", "ask"}:
                    action = "evaluate"
            elif refund_related:
                merged_draft = self._merge_drafts(
                    self.ineligible_context.get("draft") or {},
                    extraction.draft,
                    keep_product=existing_product,
                )
                self.ineligible_context["draft"] = merged_draft
                reply = self._ineligible_reply(existing_product)
                return self._case_result(
                    message,
                    parsed,
                    reply,
                    action="answer",
                    draft=merged_draft,
                    evaluation=None,
                    model_used=model_for_record,
                    note=(
                        f"Product '{existing_product}' remains ineligible; no refund "
                        "evaluation performed."
                    ),
                )
            elif not corrected:
                # A general policy question does not erase the ineligible context.
                extraction = parse_extraction(parsed.get("refund"), today)

        product_check = classify_product(extraction.product)
        if refund_related and product_check.status != "eligible":
            if product_check.status == "ineligible":
                self.ineligible_context = {
                    "product": extraction.product,
                    "draft": dict(extraction.draft),
                }
                reply = self._ineligible_reply(extraction.product)
                effective_action = "answer"
                note = (
                    f"Product '{extraction.product}' classified ineligible; "
                    "refused without evaluation or record."
                )
            else:
                reply = self._clarification_reply(product_check)
                effective_action = "ask"
                note = (
                    f"Product is {product_check.status}; requested clarification "
                    "without asking other refund questions."
                )
            return self._case_result(
                message,
                parsed,
                reply,
                action=effective_action,
                draft=extraction.draft,
                evaluation=None,
                model_used=model_for_record,
                note=note,
            )

        # ---------- deterministic evaluation / duplicate protection ----------
        evaluation: dict[str, Any] | None = None
        effective_action = action
        record_note: str | None = None

        if action == "evaluate":
            if (
                extraction.missing
                or extraction.invalid
                or extraction.request is None
                or extraction.signature is None
            ):
                reply = follow_up_reply(extraction.missing, extraction.invalid)
                effective_action = "ask"
            else:
                signature = extraction.signature
                if signature in self.pending_by_signature:
                    existing_id = self.pending_by_signature[signature]
                    reply = (
                        f"This refund is already pending manager approval as "
                        f"{existing_id}. No duplicate record was created."
                    )
                    effective_action = "answer"
                    record_note = (
                        f"Duplicate pending refund request matched existing case "
                        f"{existing_id}; no new record."
                    )
                elif signature in self.terminal_by_signature:
                    existing = self.terminal_by_signature[signature]
                    reply = (
                        "This refund was already checked in this session — "
                        f"{existing['decision']}. {existing['action']} "
                        f"(Logged as {existing['id']} in {self.store.path.name}.)"
                    )
                    effective_action = "answer"
                    record_note = (
                        f"Duplicate terminal refund request matched existing case "
                        f"{existing['id']}; no new record."
                    )
                else:
                    request = extraction.request
                    outcome = evaluate_refund(request)
                    record = build_record(
                        request,
                        outcome,
                        model_for_record,
                        product=extraction.product,
                        customer_reason=extraction.customer_reason,
                    )
                    try:
                        self.store.append(record)
                    except RuntimeError as exc:
                        raise GeminiError(str(exc)) from exc
                    evaluation = record
                    if outcome.decision == Decision.ASK_MANAGER:
                        self.pending_cases[record["id"]] = {
                            "id": record["id"],
                            "signature": signature,
                            "product": record.get("product"),
                            "amount": record.get("amount"),
                            "payment_method": record.get("payment_method"),
                            "manager_status": "pending",
                            "requested_info": None,
                            "record": record,
                        }
                        self.pending_by_signature[signature] = record["id"]
                        record_note = (
                            f"Refund {record['id']} evaluated against the SOP and "
                            "saved as pending manager approval. Decision: "
                            f"{record['decision']}. Action: {record['action']}"
                        )
                    else:
                        self.terminal_by_signature[signature] = record
                        self.terminal_cases[record["id"]] = record
                        self.processed.append(
                            f"{record['id']}: ₹{format_inr(request.amount)} via "
                            f"{request.payment_method}, purchased "
                            f"{record['purchase_date']} -> {record['decision']} "
                            f"({record['action']})"
                        )
                        record_note = (
                            f"Refund {record['id']} evaluated against the SOP and "
                            f"saved. Decision: {record['decision']}. "
                            f"Action: {record['action']}"
                        )
                    if not reply:
                        reply = "Checked against the Cafe refund SOP."
        elif not reply:
            reply = "How can I help with a refund?"

        return self._case_result(
            message,
            parsed,
            reply,
            action=effective_action,
            draft=extraction.draft,
            evaluation=evaluation,
            model_used=model_for_record,
            note=record_note,
        )

    # ---------- streaming with retry/failover ----------

    def _stream_error_message(
        self, last_error: GeminiError | None, attempted_models: list[str]
    ) -> str:
        if last_error is None:
            return "Gemini did not return a response. Please try again."
        if len(attempted_models) > 1:
            return (
                "All configured Gemini models failed. "
                f"Last error: {last_error}"
            )
        return str(last_error)

    def chat_stream(self, message: str) -> Iterator[dict[str, Any]]:
        """Stream reply deltas with bounded retry and model failover.

        A partial generation is explicitly reset before another attempt/model
        starts, so fallback text is never concatenated with failed output.
        Evaluation and store updates happen only after a complete response.
        """
        with self.lock:
            today, system_instruction, contents = self._build_turn(message)
            parsed: dict[str, Any] | None = None
            model_used: str | None = None
            last_error: GeminiError | None = None
            attempted_models: list[str] = []

            for model_index, model in enumerate(self.models):
                if model_index > 0:
                    yield {
                        "type": "status",
                        "state": "switching",
                        "from_model": self.models[model_index - 1],
                        "model": model,
                        "message": (
                            f"Switching to fallback model {model}..."
                        ),
                    }
                attempts = self.config.max_retries + 1
                switch_model = False
                for attempt in range(attempts):
                    if attempt > 0:
                        delay = retry_delay(
                            self.config, attempt - 1, last_error
                        )
                        yield {
                            "type": "status",
                            "state": "retrying",
                            "model": model,
                            "attempt": attempt + 1,
                            "max_attempts": attempts,
                            "delay": delay,
                            "message": (
                                f"Retrying {model} "
                                f"(attempt {attempt + 1}/{attempts})..."
                            ),
                        }
                        if delay > 0:
                            time.sleep(delay)
                    yield {
                        "type": "status",
                        "state": "generating",
                        "model": model,
                        "message": f"Generating with {model}...",
                    }
                    emitted_this_attempt = False
                    raw_text = ""
                    inner: Iterator[dict[str, Any]] | None = None
                    try:
                        inner = stream_gemini(
                            self.api_key,
                            model,
                            system_instruction,
                            contents,
                            timeout=self.config.timeout,
                        )
                        for event in inner:
                            event_type = event.get("type")
                            if event_type == "delta":
                                text = event.get("text", "")
                                if text:
                                    emitted_this_attempt = True
                                    yield {"type": "delta", "text": text}
                            elif event_type == "complete":
                                raw_text = event.get("raw", "")
                    except GeminiError as exc:
                        last_error = exc
                        if emitted_this_attempt:
                            yield {
                                "type": "reset",
                                "reason": str(exc),
                                "message": (
                                    "Incomplete response cleared; retrying with "
                                    "a clean generation."
                                ),
                            }
                        if not exc.retryable:
                            raise
                        if emitted_this_attempt:
                            # Do not concatenate another generation onto partial
                            # output; move directly to the fallback model.
                            switch_model = True
                            break
                        if attempt + 1 < attempts:
                            continue
                        switch_model = True
                        break
                    except Exception as exc:
                        debug_log("Unhandled Gemini stream error", traceback.format_exc())
                        last_error = GeminiError(
                            f"Gemini streaming failed: {type(exc).__name__}: {exc}",
                            retryable=False,
                            kind="unexpected",
                        )
                        if emitted_this_attempt:
                            yield {
                                "type": "reset",
                                "reason": str(last_error),
                                "message": "Incomplete response cleared.",
                            }
                        raise last_error from exc
                    finally:
                        if inner is not None:
                            try:
                                inner.close()
                            except Exception:
                                pass

                    if switch_model:
                        break

                    try:
                        parsed = _parse_model_json(raw_text)
                        model_used = model
                        break
                    except (json.JSONDecodeError, ValueError) as exc:
                        last_error = GeminiError(
                            "Gemini returned an unreadable response. No refund "
                            "was evaluated. Please try again.",
                            retryable=False,
                            kind="schema",
                        )
                        debug_log("Unparseable model JSON", raw_text)
                        if emitted_this_attempt:
                            yield {
                                "type": "reset",
                                "reason": str(last_error),
                                "message": "Incomplete response cleared.",
                            }
                        raise last_error from exc

                if parsed is not None:
                    break
                attempted_models.append(model)
                if not switch_model and last_error is not None and not last_error.retryable:
                    raise last_error
                if model_index + 1 < len(self.models):
                    continue
                if last_error is not None:
                    raise GeminiError(
                        self._stream_error_message(last_error, attempted_models),
                        last_error.status,
                        retryable=last_error.retryable,
                        kind=last_error.kind,
                        retry_after=last_error.retry_after,
                    )
                raise GeminiError(
                    "Gemini returned an incomplete response. Please try again."
                )

            if parsed is None:
                raise GeminiError(
                    self._stream_error_message(last_error, attempted_models)
                )

            result = self._finalize_turn(
                message, parsed, today, model_used=model_used
            )
            yield {"type": "final", "result": result}

    def chat(self, message: str) -> dict[str, Any]:
        result: dict[str, Any] | None = None
        stream = self.chat_stream(message)
        try:
            for event in stream:
                if event.get("type") == "final":
                    result = event.get("result")
        finally:
            stream.close()
        if result is None:
            raise GeminiError(
                "Gemini returned an incomplete response. Please try again."
            )
        return result


class BackendHandler(BaseHTTPRequestHandler):
    server_version = "RefundChatbot/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _authorized(self) -> bool:
        token = self.headers.get("X-Refund-Token", "")
        if not hmac.compare_digest(token, self.server.auth_token):
            self._send_json(401, {"error": "Unauthorized"})
            return False
        return True

    def do_GET(self) -> None:  # noqa: N802
        if not self._authorized():
            return
        path = self.path.split("?", 1)[0]
        if path == "/health":
            self._send_json(
                200,
                {
                    "ok": True,
                    "model": self.server.model,
                    "fallback_model": getattr(self.server, "fallback_model", None),
                    "models": self.server.service.models,
                    "sop_source": self.server.sop_source,
                },
            )
            return
        self._send_json(404, {"error": "Not found"})

    def _read_message(self) -> str | None:
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        if length <= 0 or length > 128 * 1024:
            self._send_json(400, {"error": "Invalid request body."})
            return None
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"error": "Invalid JSON body."})
            return None
        message = payload.get("message") if isinstance(payload, dict) else None
        if not isinstance(message, str) or not message.strip():
            self._send_json(400, {"error": "Message cannot be empty."})
            return None
        if len(message) > MAX_MESSAGE_CHARS:
            self._send_json(
                400,
                {"error": f"Message is too long (max {MAX_MESSAGE_CHARS} characters)."},
            )
            return None
        return message.strip()

    def _start_sse(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        self.wfile.flush()

    def _send_sse_event(self, event_name: str, payload: dict[str, Any]) -> bool:
        data = json.dumps(payload, ensure_ascii=False)
        frame = f"event: {event_name}\ndata: {data}\n\n".encode("utf-8")
        try:
            self.wfile.write(frame)
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionResetError, OSError):
            return False

    def _handle_stream(self, message: str) -> None:
        try:
            self._start_sse()
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True
            return
        stream = self.server.service.chat_stream(message)
        visible_delta = False
        reset_sent = False
        sent_final = False
        try:
            for event in stream:
                kind = event.get("type")
                if kind == "delta":
                    if not self._send_sse_event(
                        "delta", {"text": event.get("text", "")}
                    ):
                        break
                    visible_delta = True
                elif kind == "status":
                    payload = {
                        key: value
                        for key, value in event.items()
                        if key != "type"
                    }
                    if not self._send_sse_event("status", payload):
                        break
                elif kind == "reset":
                    payload = {
                        key: value
                        for key, value in event.items()
                        if key != "type"
                    }
                    if not self._send_sse_event("reset", payload):
                        break
                    visible_delta = False
                    reset_sent = True
                elif kind == "final":
                    sent_final = self._send_sse_event(
                        "final", event.get("result", {})
                    )
                    break
        except GeminiError as exc:
            if not sent_final:
                error_text = str(exc)
                if reset_sent:
                    error_text = error_text.replace(
                        "The response above is incomplete and no refund was evaluated. ",
                        "The incomplete response was cleared and no refund was evaluated. ",
                    )
                if visible_delta and "incomplete" not in error_text.lower():
                    error_text = (
                        "The response above is incomplete and no refund was evaluated. "
                        + error_text
                    )
                self._send_sse_event("error", {"error": error_text})
        except Exception as exc:  # keep the UI alive on unexpected failures
            debug_log("Unhandled backend error", traceback.format_exc())
            if not sent_final:
                error_text = f"Unexpected backend error: {type(exc).__name__}: {exc}"
                if reset_sent:
                    error_text = (
                        "The incomplete response was cleared and no refund was "
                        "evaluated. " + error_text
                    )
                elif visible_delta:
                    error_text = (
                        "The response above is incomplete and no refund was evaluated. "
                        + error_text
                    )
                self._send_sse_event("error", {"error": error_text})
        finally:
            stream.close()

    def do_POST(self) -> None:  # noqa: N802
        if not self._authorized():
            return
        path = self.path.split("?", 1)[0]
        if path == "/reset":
            self.server.service.reset()
            self._send_json(200, {"ok": True})
            return
        if path not in {"/chat", "/chat/stream"}:
            self._send_json(404, {"error": "Not found"})
            return

        message = self._read_message()
        if message is None:
            return
        if path == "/chat/stream":
            self._handle_stream(message)
            return

        try:
            result = self.server.service.chat(message)
        except GeminiError as exc:
            self._send_json(502, {"error": str(exc)})
            return
        except Exception as exc:  # keep the UI alive on unexpected failures
            debug_log("Unhandled backend error", traceback.format_exc())
            self._send_json(
                500,
                {"error": f"Unexpected backend error: {type(exc).__name__}: {exc}"},
            )
            return
        self._send_json(200, result)


class BackendServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        service: ChatService,
        auth_token: str,
        model: str,
        sop_source: str,
    ) -> None:
        self.service = service
        self.auth_token = auth_token
        self.model = model
        self.fallback_model = service.config.fallback_model
        self.sop_source = sop_source
        super().__init__(server_address, BackendHandler)


def _ensure_ui_dependencies() -> str:
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node.js (node) is required for the React Ink interface.")
    if not (UI_DIR / "cli.js").exists():
        raise RuntimeError(f"Ink frontend not found at {UI_DIR / 'cli.js'}.")
    if not (UI_DIR / "node_modules" / "ink").exists():
        npm = shutil.which("npm")
        if not npm:
            raise RuntimeError(
                "Ink dependencies are missing. Install Node.js/npm and run "
                "`npm install` inside ink_chat/."
            )
        print("Installing Ink frontend dependencies (first run)...", file=sys.stderr)
        proc = subprocess.run(
            [npm, "install", "--no-audit", "--no-fund"],
            cwd=str(UI_DIR),
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError("`npm install` failed inside ink_chat/.")
    return node


def run_ui(api_key: str, model_or_config: str | FailoverConfig) -> int:
    if isinstance(model_or_config, FailoverConfig):
        config = model_or_config
    else:
        config = load_failover_config(primary_model=model_or_config)
    model = config.primary_model
    try:
        node = _ensure_ui_dependencies()
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    sop_text, sop_source = load_sop_text()
    refunds_path = Path(
        os.environ.get("REFUNDS_FILE", str(DEFAULT_REFUNDS_FILE))
    ).expanduser()
    store = RefundStore(refunds_path)
    service = ChatService(api_key, model, sop_text, store, config=config)
    token = secrets.token_urlsafe(24)

    try:
        server = BackendServer(("127.0.0.1", 0), service, token, model, sop_source)
    except OSError as exc:
        print(f"Error: could not start local backend: {exc}", file=sys.stderr)
        return 2
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    env = os.environ.copy()
    env.update(
        {
            "REFUND_BACKEND_URL": f"http://127.0.0.1:{port}",
            "REFUND_BACKEND_TOKEN": token,
            "REFUND_MODEL": model,
            "REFUND_FALLBACK_MODEL": config.fallback_model or "",
            "REFUND_SOP_SOURCE": sop_source,
            "REFUND_LOG_FILE": refunds_path.name,
            "PYTHONUNBUFFERED": "1",
        }
    )

    child: subprocess.Popen[Any] | None = None
    try:
        child = subprocess.Popen([node, str(UI_DIR / "cli.js")], cwd=str(UI_DIR), env=env)
        return_code = child.wait()
        return 0 if return_code == 130 else return_code
    except KeyboardInterrupt:
        if child is not None and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
        return 130
    finally:
        server.shutdown()
        server.server_close()


def run_self_test() -> int:
    """Offline checks for SOP loading, extraction, evaluation, and JSON log."""
    module = sys.modules[__name__]
    failures = 0

    def check(name: str, condition: bool) -> None:
        nonlocal failures
        status = "PASS" if condition else "FAIL"
        print(f"[{status}] {name}")
        if not condition:
            failures += 1

    sop, _source = load_sop_text()
    for phrase in (
        "within 7 days of purchase",
        "must show the bill",
        "has been opened gets no refund",
        "above ₹500 need manager approval",
    ):
        check(f"SOP contains: {phrase}", phrase in sop)

    today = date(2026, 12, 21)
    base = {
        "product": "masala chai",
        "customer_reason": "Too salty",
        "purchase_date": "2026-12-18",
        "request_date": "2026-12-21",
        "bill_shown": True,
        "opened": False,
        "amount": 250,
        "payment_method": "cash",
    }
    extraction = parse_extraction(base, today)
    check(
        "valid extraction builds request",
        extraction.request is not None
        and not extraction.missing
        and not extraction.invalid,
    )
    if extraction.request is not None:
        check(
            "approve case (₹250, within 7 days, bill, unopened)",
            evaluate_refund(extraction.request).decision == Decision.APPROVE,
        )
        check("formatted INR amount", format_inr(extraction.request.amount) == "250")

    extraction_650 = parse_extraction({**base, "amount": 650}, today)
    check(
        "manager case (₹650)",
        extraction_650.request is not None
        and evaluate_refund(extraction_650.request).decision == Decision.ASK_MANAGER,
    )
    extraction_opened = parse_extraction({**base, "opened": True}, today)
    check(
        "reject case (opened)",
        extraction_opened.request is not None
        and evaluate_refund(extraction_opened.request).decision == Decision.REJECT,
    )
    extraction_late = parse_extraction({**base, "purchase_date": "2026-12-01"}, today)
    check(
        "reject case (8 days old)",
        extraction_late.request is not None
        and evaluate_refund(extraction_late.request).decision == Decision.REJECT,
    )
    extraction_missing = parse_extraction({**base, "bill_shown": None}, today)
    check(
        "missing bill is reported",
        extraction_missing.request is None
        and any("bill" in item for item in extraction_missing.missing),
    )
    extraction_invalid = parse_extraction({**base, "purchase_date": "18/12/2026"}, today)
    check(
        "invalid date is reported",
        extraction_invalid.request is None
        and bool(extraction_invalid.invalid),
    )
    check(
        "extraction preserves product and customer reason",
        extraction.product == "masala chai"
        and extraction.product_status == "eligible"
        and extraction.customer_reason == "Too salty",
    )

    # ---------- deterministic product classification ----------
    for product in (
        "masala chai",
        "coffee",
        "cheese pizza",
        "cup of coffee",
        "bottle of water",
        "chocolate brownie",
    ):
        check(
            f"eligible product: {product}",
            classify_product(product).status == "eligible",
        )
    for product in (
        "pokemon card",
        "gift card",
        "mobile phone",
        "coffee mug",
        "laptop",
        "shoes",
    ):
        check(
            f"ineligible product: {product}",
            classify_product(product).status == "ineligible",
        )
    for product in (None, "", "   "):
        check(
            f"missing product: {product!r}",
            classify_product(product).status == "missing",
        )
    for product in ("item", "product", "something", "mystery box"):
        check(
            f"ambiguous product: {product}",
            classify_product(product).status == "ambiguous",
        )
    check(
        "product mention detection requires explicit wording",
        product_mentioned_in_message("masala chai", "Actually it was masala chai")
        and product_mentioned_in_message("masala chai", "It was chai")
        and not product_mentioned_in_message("masala chai", "The bill was shown"),
    )

    # ---------- deterministic manager report validation ----------
    manager_cases = [
        (
            "explicit manager approval",
            "The manager approved the refund.",
            {"outcome": "approved", "evidence": "The manager approved the refund."},
            "approved",
        ),
        (
            "manager said yes",
            "Manager said yes to the refund.",
            {"outcome": "approved"},
            "approved",
        ),
        (
            "explicit manager denial",
            "The manager denied the refund.",
            {"outcome": "denied"},
            "denied",
        ),
        (
            "customer-attributed approval is ignored",
            "The customer said the manager approved it.",
            {"outcome": "approved"},
            "unclear",
        ),
        (
            "speculative approval is ignored",
            "The manager might approve the refund.",
            {"outcome": "approved"},
            "unclear",
        ),
        (
            "question is not approval",
            "Did the manager approve the refund?",
            {"outcome": "approved"},
            "unclear",
        ),
        (
            "future intention is not approval",
            "I asked the manager to approve the refund.",
            {"outcome": "approved"},
            "pending",
        ),
        (
            "not yet approved remains pending",
            "The manager hasn't approved the refund yet.",
            {"outcome": "approved"},
            "pending",
        ),
        (
            "has not approved remains pending",
            "The manager has not approved the refund.",
            {"outcome": "approved"},
            "pending",
        ),
        (
            "manager needs information",
            "The manager asked for the bill copy.",
            {"outcome": "needs_info", "requested_info": "the bill copy"},
            "needs_info",
        ),
        (
            "LLM-invented approval is rejected",
            "Here is the refund request.",
            {"outcome": "approved"},
            "unclear",
        ),
        (
            "no manager report",
            "The bill was shown.",
            {"outcome": "none"},
            "none",
        ),
    ]
    for name, message, raw_manager, expected in manager_cases:
        report = parse_manager_report(message, raw_manager)
        check(
            f"manager report: {name}",
            report.outcome == expected,
        )

    import io
    import tempfile
    from datetime import timedelta
    from unittest import mock

    with tempfile.TemporaryDirectory() as tmp:
        store = RefundStore(Path(tmp) / "refunds.json")
        if extraction.request is not None:
            outcome = evaluate_refund(extraction.request)
            record = build_record(
                extraction.request,
                outcome,
                DEFAULT_MODEL,
                product=extraction.product,
                customer_reason=extraction.customer_reason,
            )
            store.append(record)
            data = json.loads((Path(tmp) / "refunds.json").read_text(encoding="utf-8"))
            check(
                "refund saved to refunds.json",
                len(data.get("refunds", [])) == 1
                and data["refunds"][0]["decision"] == "Approve"
                and data["refunds"][0]["amount"] == 250,
            )
            original_id = record["id"]
            original_created = record["created_at"]
            updated = store.update(
                original_id,
                lambda current: {
                    "decision": "Approve",
                    "manager_review": {"status": "approved"},
                },
            )
            check(
                "store.update preserves id/created_at and original fields",
                updated["id"] == original_id
                and updated["created_at"] == original_created
                and updated["product"] == "masala chai"
                and updated["customer_reason"] == "Too salty"
                and updated["manager_review"]["status"] == "approved"
                and len(store.records()) == 1,
            )
            # Older refund records without new fields remain readable.
            legacy_path = Path(tmp) / "legacy.json"
            legacy_path.write_text(
                json.dumps(
                    {
                        "refunds": [
                            {
                                "id": "RF-20260101-ABCDEF",
                                "created_at": "2026-01-01T10:00:00+05:30",
                                "decision": "Approve",
                                "amount": 100,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            legacy_store = RefundStore(legacy_path)
            check(
                "legacy refunds.json records remain compatible",
                legacy_store.records()[0]["id"] == "RF-20260101-ABCDEF",
            )

    # ---------- incremental reply extraction ----------
    def extract_incremental(text: str) -> str:
        extractor = ReplyStreamExtractor()
        return "".join(extractor.feed(ch) for ch in text)

    reply_text = 'Hello "world" \\ path\nline2 — café ₹ 😀'
    reply_json = json.dumps(
        {"reply": reply_text, "action": "answer", "refund": None},
        ensure_ascii=False,
    )
    reply_json_ascii = json.dumps(
        {"reply": reply_text, "action": "answer", "refund": None},
        ensure_ascii=True,
    )
    check(
        "reply extractor handles incremental unicode JSON",
        extract_incremental(reply_json) == reply_text,
    )
    check(
        "reply extractor handles split escapes and surrogate pairs",
        extract_incremental(reply_json_ascii) == reply_text,
    )

    later_json = (
        '{"action":"answer","refund":{"purchase_date":null,"note":"{ not reply }",'
        '"opened":false},"extra":[1,{"reply":"nested"}],"reply":"Top-level only"}'
    )
    later_extractor = ReplyStreamExtractor()
    later_deltas = "".join(later_extractor.feed(ch) for ch in later_json)
    check(
        "reply extractor ignores other fields and nested reply keys",
        later_deltas == "Top-level only"
        and later_extractor.found_reply
        and later_extractor.reply_finished,
    )

    partial_extractor = ReplyStreamExtractor()
    partial_pieces = [
        partial_extractor.feed(ch) for ch in '{"reply": "Hi \\u00'
    ]
    partial_before = "".join(partial_pieces)
    partial_pieces.extend(
        partial_extractor.feed(ch) for ch in 'e9 \\"there\\"!"}'
    )
    check(
        "reply extractor buffers incomplete escapes and completes them",
        partial_before == "Hi "
        and "".join(partial_pieces) == 'Hi é "there"!'
        and partial_extractor.reply_finished,
    )

    # ---------- incremental SSE parsing ----------
    sse_text = (
        ": keep-alive\r\n"
        'event: delta\r\ndata: {"text":"café ₹ 😀"}\r\n\r\n'
        'event: final\ndata: {"reply":"done"}\n\n'
    )
    sse_bytes = sse_text.encode("utf-8")
    expected_sse = [
        {"event": "delta", "data": '{"text":"café ₹ 😀"}'},
        {"event": "final", "data": '{"reply":"done"}'},
    ]
    split_ok = True
    for split in range(len(sse_bytes) + 1):
        parser = SSEParser()
        events = (
            parser.feed(sse_bytes[:split])
            + parser.feed(sse_bytes[split:])
            + parser.finish()
        )
        if events != expected_sse:
            split_ok = False
            break
    check("SSE parser handles every byte split and UTF-8 boundaries", split_ok)

    parser = SSEParser()
    byte_events: list[dict[str, str]] = []
    for index in range(len(sse_bytes)):
        byte_events.extend(parser.feed(sse_bytes[index : index + 1]))
    byte_events.extend(parser.finish())
    check("SSE parser handles one-byte chunks", byte_events == expected_sse)

    parser = SSEParser()
    extra_events = parser.feed(
        b": ping\n\nevent: x\ndata: a\ndata: b\r\n\r\ndata: tail"
    )
    extra_events.extend(parser.finish())
    check(
        "SSE parser handles comments, multi-line data, and EOF flush",
        extra_events
        == [
            {"event": "x", "data": "a\nb"},
            {"event": "message", "data": "tail"},
        ],
    )

    # ---------- Gemini streaming client (fake HTTP responses) ----------
    class FakeResponse:
        def __init__(
            self,
            chunks: list[bytes],
            error_after: int | None = None,
        ) -> None:
            self._chunks = list(chunks)
            self._error_after = error_after
            self._reads = 0
            self.closed = False

        def __enter__(self) -> "FakeResponse":
            return self

        def __exit__(self, *_exc: Any) -> bool:
            self.closed = True
            return False

        def read1(self, _size: int) -> bytes:
            if self._error_after is not None and self._reads >= self._error_after:
                raise OSError("connection dropped")
            if not self._chunks:
                return b""
            self._reads += 1
            return self._chunks.pop(0)

    def gemini_sse(envelopes: list[dict[str, Any]]) -> bytes:
        return "".join(
            "data: " + json.dumps(envelope, ensure_ascii=False) + "\n\n"
            for envelope in envelopes
        ).encode("utf-8")

    def run_stream(
        responses: list[Any],
    ) -> tuple[list[dict[str, Any]], int, list[Any]]:
        requests_seen: list[Any] = []
        index = {"value": 0}

        def fake_urlopen(request: Any, timeout: int = 120) -> Any:
            requests_seen.append(request)
            item = responses[index["value"]]
            index["value"] += 1
            if isinstance(item, Exception):
                raise item
            return item

        events: list[dict[str, Any]] = []
        with mock.patch.object(
            urllib.request, "urlopen", side_effect=fake_urlopen
        ), mock.patch.object(time, "sleep", lambda *_: None):
            try:
                for event in stream_gemini(
                    "test-key", "test-model", "system", [{"role": "user", "parts": []}]
                ):
                    events.append(event)
            except GeminiError as exc:
                events.append(
                    {
                        "type": "raised",
                        "error": str(exc),
                        "retryable": exc.retryable,
                        "kind": exc.kind,
                        "status": exc.status,
                    }
                )
        return events, index["value"], requests_seen

    full_model = json.dumps(
        {"reply": 'Hello "café"!', "action": "answer", "refund": None},
        ensure_ascii=False,
    )
    split_at = 12
    envelopes = [
        {
            "candidates": [
                {
                    "content": {
                        "parts": [{"text": full_model[:split_at]}]
                    }
                }
            ]
        },
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"thought": True, "text": '{"reply":"WRONG"}'},
                            {"text": full_model[split_at:25]},
                            {"text": full_model[25:]},
                        ]
                    },
                    "finishReason": "STOP",
                }
            ]
        },
    ]
    stream_payload = gemini_sse(envelopes)
    chunks = [stream_payload[:17], stream_payload[17:53], stream_payload[53:]]
    normal_response = FakeResponse(chunks)
    events, call_count, requests_seen = run_stream([normal_response])
    deltas = "".join(e.get("text", "") for e in events if e.get("type") == "delta")
    complete = [e for e in events if e.get("type") == "complete"]
    request = requests_seen[0] if requests_seen else None
    check(
        "stream_gemini consumes all parts including non-empty final event",
        call_count == 1
        and deltas == 'Hello "café"!'
        and len(complete) == 1
        and complete[0].get("raw") == full_model
        and normal_response.closed
        and request is not None
        and request.full_url.endswith(":streamGenerateContent?alt=sse")
        and request.get_header("X-goog-api-key") == "test-key",
    )

    truncated = FakeResponse(
        [
            gemini_sse(
                [
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [{"text": '{"reply":"partial'}]
                                },
                                "finishReason": "MAX_TOKENS",
                            }
                        ]
                    }
                ]
            )
        ]
    )
    events, call_count, _ = run_stream([truncated])
    raised = [e for e in events if e.get("type") == "raised"]
    check(
        "stream_gemini rejects MAX_TOKENS without evaluating partial JSON",
        call_count == 1
        and not any(e.get("type") == "complete" for e in events)
        and len(raised) == 1
        and "MAX_TOKENS" in raised[0]["error"]
        and "incomplete" in raised[0]["error"].lower()
        and truncated.closed,
    )

    blocked = FakeResponse(
        [gemini_sse([{"promptFeedback": {"blockReason": "SAFETY"}}])]
    )
    events, _, _ = run_stream([blocked])
    raised = [e for e in events if e.get("type") == "raised"]
    check(
        "stream_gemini rejects blocked responses",
        len(raised) == 1 and "SAFETY" in raised[0]["error"],
    )

    no_finish = FakeResponse(
        [
            gemini_sse(
                [
                    {
                        "candidates": [
                            {"content": {"parts": [{"text": full_model}]}}
                        ]
                    }
                ]
            )
        ]
    )
    events, _, _ = run_stream([no_finish])
    check(
        "stream_gemini rejects stream without finishReason",
        any(e.get("type") == "raised" for e in events)
        and not any(e.get("type") == "complete" for e in events),
    )

    malformed_stream = FakeResponse(
        [b"event: message\ndata: {not-json}\n\n"]
    )
    events, call_count, _ = run_stream([malformed_stream])
    raised = [e for e in events if e.get("type") == "raised"]
    check(
        "stream_gemini treats malformed stream events as non-retryable",
        call_count == 1
        and len(raised) == 1
        and raised[0]["retryable"] is False
        and raised[0]["kind"] == "invalid_stream",
    )

    busy_error = urllib.error.HTTPError(
        "https://example.test",
        503,
        "busy",
        {},
        io.BytesIO(b'{"error":{"message":"busy"}}'),
    )
    events, call_count, _ = run_stream([busy_error])
    raised = [e for e in events if e.get("type") == "raised"]
    check(
        "stream_gemini classifies 503 as retryable without internal retry",
        call_count == 1
        and len(raised) == 1
        and raised[0]["retryable"] is True
        and raised[0]["status"] == 503
        and raised[0]["kind"] == "http",
    )

    for status in (400, 401, 403, 404):
        permanent_error = urllib.error.HTTPError(
            "https://example.test",
            status,
            "permanent",
            {},
            io.BytesIO(b'{"error":{"message":"permanent"}}'),
        )
        events, call_count, _ = run_stream([permanent_error])
        raised = [e for e in events if e.get("type") == "raised"]
        check(
            f"stream_gemini classifies HTTP {status} as non-retryable",
            call_count == 1
            and len(raised) == 1
            and raised[0]["retryable"] is False
            and raised[0]["status"] == status,
        )

    timeout_error = urllib.error.URLError(TimeoutError("timed out"))
    events, call_count, _ = run_stream([timeout_error])
    raised = [e for e in events if e.get("type") == "raised"]
    check(
        "stream_gemini classifies timeout as retryable",
        call_count == 1
        and len(raised) == 1
        and raised[0]["retryable"] is True
        and raised[0]["kind"] == "timeout",
    )

    connection_error = urllib.error.URLError(OSError("connection refused"))
    events, call_count, _ = run_stream([connection_error])
    raised = [e for e in events if e.get("type") == "raised"]
    check(
        "stream_gemini classifies connection failure as retryable",
        call_count == 1
        and len(raised) == 1
        and raised[0]["retryable"] is True
        and raised[0]["kind"] == "network",
    )

    partial_drop = FakeResponse(
        [
            gemini_sse(
                [
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [{"text": '{"reply":"Hel'}]
                                }
                            }
                        ]
                    }
                ]
            )
        ],
        error_after=1,
    )
    events, call_count, _ = run_stream([partial_drop])
    raised = [e for e in events if e.get("type") == "raised"]
    check(
        "stream_gemini does not restart after partial delta",
        call_count == 1
        and any(e.get("type") == "delta" for e in events)
        and not any(e.get("type") == "complete" for e in events)
        and len(raised) == 1
        and "incomplete" in raised[0]["error"].lower()
        and partial_drop.closed,
    )

    # ---------- ChatService streaming behavior ----------
    today_live = date.today()
    base_live = {
        "product": "masala chai",
        "customer_reason": "Too salty",
        "purchase_date": (today_live - timedelta(days=3)).isoformat(),
        "request_date": today_live.isoformat(),
        "bill_shown": True,
        "opened": False,
        "amount": 250,
        "payment_method": "cash",
    }

    def no_manager() -> dict[str, Any]:
        return {
            "outcome": "none",
            "details": None,
            "requested_info": None,
            "evidence": None,
            "case_id": None,
        }

    def make_payload(**overrides: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "reply": "Checking that against the SOP.",
            "action": "evaluate",
            "refund": dict(base_live),
            "manager": no_manager(),
        }
        payload.update(overrides)
        return payload

    def test_config(
        primary: str = "test-model",
        fallback: str | None = None,
        max_retries: int = 1,
        base_delay: float = 0.0,
    ) -> FailoverConfig:
        return FailoverConfig(
            primary_model=primary,
            fallback_model=fallback,
            max_retries=max_retries,
            base_delay=base_delay,
            max_delay=max(1.0, base_delay),
            jitter=0.0,
            timeout=5.0,
        )

    def fake_stream_factory(payloads: dict[str, Any]):
        def fake_stream(api_key, model, system_instruction, contents, timeout=120):
            message = contents[-1]["parts"][0]["text"]
            item = payloads[message]
            if isinstance(item, BaseException):
                raise item
            if isinstance(item, tuple) and item and item[0] == "delta-error":
                yield {"type": "delta", "text": item[1]}
                raise GeminiError(item[2])
            raw = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
            extractor = ReplyStreamExtractor()
            for index in range(0, len(raw), 9):
                delta = extractor.feed(raw[index : index + 9])
                if delta:
                    yield {"type": "delta", "text": delta}
            yield {"type": "complete", "raw": raw}

        return fake_stream

    def collect_chat(
        service: ChatService, message: str
    ) -> tuple[list[dict[str, Any]], str | None]:
        events: list[dict[str, Any]] = []
        raised_error: str | None = None
        try:
            for event in service.chat_stream(message):
                events.append(event)
        except GeminiError as exc:
            raised_error = str(exc)
        return events, raised_error

    def final_of(events: list[dict[str, Any]]) -> dict[str, Any] | None:
        finals = [e["result"] for e in events if e.get("type") == "final"]
        return finals[0] if len(finals) == 1 else None

    def status_states(events: list[dict[str, Any]]) -> list[str]:
        return [
            str(e.get("state"))
            for e in events
            if e.get("type") == "status"
        ]

    # Centralized default model configuration.
    with mock.patch.dict(os.environ, {}, clear=True):
        defaults = load_failover_config()
    check(
        "centralized failover defaults use primary and fallback models",
        defaults.primary_model == "gemini-3.8-flash"
        and defaults.fallback_model == "gemini-3.5-flash-lite"
        and defaults.models == ["gemini-3.8-flash", "gemini-3.5-flash-lite"],
    )

    with tempfile.TemporaryDirectory() as tmp:
        store_path = Path(tmp) / "refunds.json"
        service = ChatService(
            "test-key",
            "test-model",
            sop,
            RefundStore(store_path),
            config=test_config("test-model", None),
        )
        payloads = {
            "approve": make_payload(),
            "reject": make_payload(refund={**base_live, "opened": True}),
            "manager": make_payload(refund={**base_live, "amount": 650}),
            "manager duplicate": make_payload(refund={**base_live, "amount": 650}),
            "The manager asked for the bill copy.": {
                "reply": "Okay.",
                "action": "answer",
                "refund": None,
                "manager": {
                    "outcome": "needs_info",
                    "details": "Asked for bill copy",
                    "requested_info": "bill copy",
                    "evidence": "The manager asked for the bill copy.",
                    "case_id": None,
                },
            },
            "I haven't asked the manager yet.": {
                "reply": "Okay.",
                "action": "answer",
                "refund": None,
                "manager": {
                    "outcome": "not_asked",
                    "details": None,
                    "requested_info": None,
                    "evidence": "I haven't asked the manager yet.",
                    "case_id": None,
                },
            },
            "The customer said the manager approved it.": {
                "reply": "Okay.",
                "action": "answer",
                "refund": None,
                "manager": {
                    "outcome": "approved",
                    "details": "Customer claims approval",
                    "requested_info": None,
                    "evidence": "The customer said the manager approved it.",
                    "case_id": None,
                },
            },
            "The manager approved it.": {
                "reply": "Okay.",
                "action": "answer",
                "refund": None,
                "manager": {
                    "outcome": "approved",
                    "details": "Manager approved the refund",
                    "requested_info": None,
                    "evidence": "The manager approved it.",
                    "case_id": None,
                },
            },
            "The manager approved it again.": {
                "reply": "Okay.",
                "action": "answer",
                "refund": None,
                "manager": {
                    "outcome": "approved",
                    "details": "Manager approved the refund",
                    "requested_info": None,
                    "evidence": "The manager approved it again.",
                    "case_id": None,
                },
            },
            "missing": make_payload(refund={**base_live, "bill_shown": None}),
            "broken": '{"reply":"Checking',
            "answer": {
                "reply": "Hello from YoRHa.",
                "action": "answer",
                "refund": None,
                "manager": no_manager(),
            },
            "card request": make_payload(
                refund={
                    **base_live,
                    "product": "pokemon card",
                    "customer_reason": "Gift purchase",
                }
            ),
            "card more info": make_payload(
                refund={
                    **base_live,
                    "product": None,
                    "customer_reason": None,
                    "amount": 300,
                    "opened": False,
                }
            ),
            "Actually it was masala chai": make_payload(
                refund={
                    "product": "masala chai",
                    "customer_reason": None,
                    "purchase_date": None,
                    "request_date": None,
                    "bill_shown": None,
                    "opened": None,
                    "amount": None,
                    "payment_method": None,
                }
            ),
            "missing product": make_payload(
                refund={**base_live, "product": None}
            ),
            "ambiguous product": make_payload(
                refund={**base_live, "product": "item"}
            ),
            "ineligible ask": {
                "reply": "What was the bill?",
                "action": "ask",
                "refund": {**base_live, "product": "mobile phone"},
                "manager": no_manager(),
            },
        }
        with mock.patch.object(
            module, "stream_gemini", fake_stream_factory(payloads)
        ):
            events, raised_error = collect_chat(service, "approve")
            approve_final = final_of(events)
            check(
                "streaming approve case evaluates and saves",
                raised_error is None
                and approve_final is not None
                and approve_final["evaluation"] is not None
                and approve_final["evaluation"]["decision"] == "Approve"
                and approve_final["evaluation"]["product"] == "masala chai"
                and approve_final["evaluation"]["customer_reason"] == "Too salty"
                and "".join(
                    e.get("text", "") for e in events if e.get("type") == "delta"
                )
                == "Checking that against the SOP."
                and "generating" in status_states(events),
            )

            events, raised_error = collect_chat(service, "reject")
            reject_final = final_of(events)
            check(
                "streaming reject case evaluates and saves",
                raised_error is None
                and reject_final is not None
                and reject_final["evaluation"] is not None
                and reject_final["evaluation"]["decision"] == "Reject",
            )

            events, raised_error = collect_chat(service, "manager")
            manager_final = final_of(events)
            check(
                "streaming manager case evaluates and saves as pending",
                raised_error is None
                and manager_final is not None
                and manager_final["evaluation"] is not None
                and manager_final["evaluation"]["decision"] == "Ask manager"
                and manager_final["evaluation"]["manager_review"]["status"]
                == "pending"
                and manager_final["evaluation"]["manager_review"]["requested_at"]
                and manager_final["evaluation"]["manager_review"]["decided_at"]
                is None,
            )
            manager_id = (
                manager_final["evaluation"]["id"]
                if manager_final and manager_final.get("evaluation")
                else None
            )

            saved = json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
            check(
                "streaming saves approve/reject/manager once each",
                len(saved) == 3
                and [r["decision"] for r in saved]
                == ["Approve", "Reject", "Ask manager"]
                and manager_id in service.pending_cases
                and manager_id not in service.terminal_cases,
            )

            events, raised_error = collect_chat(service, "approve")
            duplicate_final = final_of(events)
            saved_after_dup = json.loads(store_path.read_text(encoding="utf-8"))[
                "refunds"
            ]
            check(
                "streaming duplicate protection keeps one log entry",
                raised_error is None
                and duplicate_final is not None
                and duplicate_final["evaluation"] is None
                and duplicate_final["action"] == "answer"
                and "already checked" in duplicate_final["reply"]
                and len(saved_after_dup) == 3,
            )

            events, raised_error = collect_chat(service, "manager duplicate")
            pending_duplicate = final_of(events)
            check(
                "duplicate pending manager case does not create a second record",
                raised_error is None
                and pending_duplicate is not None
                and pending_duplicate["evaluation"] is None
                and pending_duplicate["action"] == "answer"
                and "already pending" in pending_duplicate["reply"]
                and manager_id in pending_duplicate["reply"]
                and len(
                    json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
                )
                == 3,
            )

            events, raised_error = collect_chat(
                service, "The manager asked for the bill copy."
            )
            needs_info_final = final_of(events)
            needs_info_record = next(
                r
                for r in json.loads(store_path.read_text(encoding="utf-8"))[
                    "refunds"
                ]
                if r["id"] == manager_id
            )
            check(
                "manager needs-info keeps the same pending case",
                raised_error is None
                and needs_info_final is not None
                and needs_info_final["evaluation"] is None
                and "bill copy" in needs_info_final["reply"]
                and needs_info_record["decision"] == "Ask manager"
                and needs_info_record["manager_review"]["status"] == "pending"
                and needs_info_record["manager_review"]["requested_info"]
                == "bill copy"
                and len(
                    json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
                )
                == 3,
            )

            events, raised_error = collect_chat(
                service, "I haven't asked the manager yet."
            )
            not_asked_final = final_of(events)
            check(
                "manager not-asked keeps the case pending",
                raised_error is None
                and not_asked_final is not None
                and "not been asked" in not_asked_final["reply"]
                and next(
                    r
                    for r in json.loads(store_path.read_text(encoding="utf-8"))[
                        "refunds"
                    ]
                    if r["id"] == manager_id
                )["manager_review"]["status"]
                == "pending",
            )

            events, raised_error = collect_chat(
                service, "The customer said the manager approved it."
            )
            speculative_final = final_of(events)
            speculative_record = next(
                r
                for r in json.loads(store_path.read_text(encoding="utf-8"))[
                    "refunds"
                ]
                if r["id"] == manager_id
            )
            check(
                "customer/speculative manager statement never approves",
                raised_error is None
                and speculative_final is not None
                and speculative_final["evaluation"] is None
                and speculative_record["decision"] == "Ask manager"
                and speculative_record["manager_review"]["status"] == "pending",
            )

            events, raised_error = collect_chat(
                service, "The manager approved it."
            )
            approved_final = final_of(events)
            approved_record = next(
                r
                for r in json.loads(store_path.read_text(encoding="utf-8"))[
                    "refunds"
                ]
                if r["id"] == manager_id
            )
            check(
                "manager approval updates the existing record in place",
                raised_error is None
                and approved_final is not None
                and approved_final["evaluation"] is not None
                and approved_final["evaluation"]["id"] == manager_id
                and approved_record["id"] == manager_id
                and approved_record["decision"] == "Approve"
                and approved_record["customer_reason"] == "Too salty"
                and approved_record["product"] == "masala chai"
                and approved_record["amount"] == 650
                and approved_record["manager_review"]["status"] == "approved"
                and approved_record["manager_review"]["decided_at"]
                and approved_record["manager_review"]["approved_at"]
                and approved_record["manager_review"]["details"]
                and len(
                    json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
                )
                == 3,
            )
            decided_at = approved_record["manager_review"]["decided_at"]

            events, raised_error = collect_chat(
                service, "The manager approved it again."
            )
            repeated_final = final_of(events)
            repeated_record = next(
                r
                for r in json.loads(store_path.read_text(encoding="utf-8"))[
                    "refunds"
                ]
                if r["id"] == manager_id
            )
            check(
                "repeated manager approval is not reprocessed",
                raised_error is None
                and repeated_final is not None
                and repeated_final["evaluation"] is None
                and "already finalized" in repeated_final["reply"].lower()
                and repeated_record["decision"] == "Approve"
                and repeated_record["manager_review"]["decided_at"] == decided_at
                and len(
                    json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
                )
                == 3,
            )

            events, raised_error = collect_chat(service, "missing")
            missing_final = final_of(events)
            check(
                "streaming missing details asks follow-up without evaluation",
                raised_error is None
                and missing_final is not None
                and missing_final["action"] == "ask"
                and missing_final["evaluation"] is None
                and "bill" in missing_final["reply"].lower()
                and len(
                    json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
                )
                == 3,
            )

            history_before = len(service.history)
            events, raised_error = collect_chat(service, "broken")
            lock_free = service.lock.acquire(timeout=0.5)
            if lock_free:
                service.lock.release()
            check(
                "unreadable streamed JSON resets output and saves nothing",
                raised_error is not None
                and "unreadable" in raised_error.lower()
                and any(e.get("type") == "delta" for e in events)
                and any(e.get("type") == "reset" for e in events)
                and not any(e.get("type") == "final" for e in events)
                and len(service.history) == history_before
                and len(
                    json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
                )
                == 3
                and lock_free,
            )

            answer = service.chat("answer")
            check(
                "/chat service path still returns final payload",
                answer["reply"] == "Hello from YoRHa."
                and answer["action"] == "answer"
                and answer["evaluation"] is None
                and answer["model"] == "test-model",
            )

            # ---------- product eligibility in conversation ----------
            events, raised_error = collect_chat(service, "missing product")
            missing_product_final = final_of(events)
            check(
                "missing product asks only for product clarification",
                raised_error is None
                and missing_product_final is not None
                and missing_product_final["action"] == "ask"
                and missing_product_final["evaluation"] is None
                and "which food or drink item" in missing_product_final["reply"].lower()
                and "bill" not in missing_product_final["reply"].lower()
                and "payment" not in missing_product_final["reply"].lower()
                and len(
                    json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
                )
                == 3,
            )

            events, raised_error = collect_chat(service, "ambiguous product")
            ambiguous_final = final_of(events)
            check(
                "ambiguous product asks only for clarification",
                raised_error is None
                and ambiguous_final is not None
                and ambiguous_final["action"] == "ask"
                and ambiguous_final["evaluation"] is None
                and "clarify" in ambiguous_final["reply"].lower()
                and "bill" not in ambiguous_final["reply"].lower()
                and "payment" not in ambiguous_final["reply"].lower()
                and len(
                    json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
                )
                == 3,
            )

            events, raised_error = collect_chat(service, "ineligible ask")
            ineligible_ask_final = final_of(events)
            check(
                "ineligible product refuses without asking refund questions",
                raised_error is None
                and ineligible_ask_final is not None
                and ineligible_ask_final["action"] == "answer"
                and ineligible_ask_final["evaluation"] is None
                and "not covered" in ineligible_ask_final["reply"].lower()
                and "?" not in ineligible_ask_final["reply"]
                and "bill" not in ineligible_ask_final["reply"].lower()
                and len(
                    json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
                )
                == 3,
            )
            # Reset context so the card scenario starts cleanly.
            service.ineligible_context = None

            events, raised_error = collect_chat(service, "card request")
            card_final = final_of(events)
            check(
                "ineligible card gets polite refusal and no record",
                raised_error is None
                and card_final is not None
                and card_final["evaluation"] is None
                and "pokemon card" in card_final["reply"].lower()
                and "not covered" in card_final["reply"].lower()
                and "?" not in card_final["reply"]
                and len(
                    json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
                )
                == 3,
            )

            events, raised_error = collect_chat(service, "card more info")
            card_more_final = final_of(events)
            check(
                "ineligible context is preserved when more details are supplied",
                raised_error is None
                and card_more_final is not None
                and card_more_final["evaluation"] is None
                and "pokemon card" in card_more_final["reply"].lower()
                and "not covered" in card_more_final["reply"].lower()
                and len(
                    json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
                )
                == 3,
            )

            events, raised_error = collect_chat(service, "Actually it was masala chai")
            correction_final = final_of(events)
            saved_after_correction = json.loads(
                store_path.read_text(encoding="utf-8")
            )["refunds"]
            check(
                "explicit product correction makes conversation eligible again",
                raised_error is None
                and correction_final is not None
                and correction_final["evaluation"] is not None
                and correction_final["evaluation"]["decision"] == "Approve"
                and correction_final["evaluation"]["product"] == "masala chai"
                and correction_final["evaluation"]["customer_reason"]
                == "Gift purchase"
                and len(saved_after_correction) == 4,
            )

        inner_closed = {"value": False}

        def slow_stream(api_key, model, system_instruction, contents, timeout=120):
            try:
                yield {"type": "delta", "text": "Partial"}
                yield {"type": "complete", "raw": json.dumps(make_payload())}
            finally:
                inner_closed["value"] = True

        history_before = len(service.history)
        disconnect_events: list[dict[str, Any]] = []
        with mock.patch.object(module, "stream_gemini", slow_stream):
            generator = service.chat_stream("disconnect")
            while True:
                event = next(generator)
                disconnect_events.append(event)
                if event.get("type") == "delta":
                    break
            generator.close()
        lock_free = service.lock.acquire(timeout=0.5)
        if lock_free:
            service.lock.release()
        check(
            "cancelling stream closes Gemini stream and releases lock",
            any(e.get("type") == "delta" for e in disconnect_events)
            and inner_closed["value"]
            and lock_free
            and len(service.history) == history_before,
        )

        def failing_stream(api_key, model, system_instruction, contents, timeout=120):
            yield {"type": "delta", "text": "Partial"}
            raise GeminiError(
                "Gemini stopped before completing the response "
                "(finish reason: MAX_TOKENS)."
            )

        history_before = len(service.history)
        with mock.patch.object(module, "stream_gemini", failing_stream):
            events, raised_error = collect_chat(service, "fail-mid-stream")
        lock_free = service.lock.acquire(timeout=0.5)
        if lock_free:
            service.lock.release()
        check(
            "mid-stream failure clears partial output and keeps store/history clean",
            raised_error is not None
            and "MAX_TOKENS" in raised_error
            and any(e.get("type") == "reset" for e in events)
            and not any(e.get("type") == "final" for e in events)
            and len(service.history) == history_before
            and len(json.loads(store_path.read_text(encoding="utf-8"))["refunds"])
            == 4
            and lock_free,
        )

    # ---------- manager denial, resumability, and SOP override protection ----------
    with tempfile.TemporaryDirectory() as tmp:
        store_path = Path(tmp) / "refunds.json"
        store = RefundStore(store_path)
        service = ChatService(
            "test-key",
            "test-model",
            sop,
            store,
            config=test_config("test-model", None),
        )
        payloads = {
            "deny pending": make_payload(
                refund={**base_live, "product": "coffee", "amount": 700}
            ),
            "The manager denied the refund.": {
                "reply": "Okay.",
                "action": "answer",
                "refund": None,
                "manager": {
                    "outcome": "denied",
                    "details": "Manager declined the refund",
                    "requested_info": None,
                    "evidence": "The manager denied the refund.",
                    "case_id": None,
                },
            },
            "New refund for latte": make_payload(
                refund={**base_live, "product": "latte", "amount": 800}
            ),
            "The manager approved the refund.": {
                "reply": "Okay.",
                "action": "answer",
                "refund": None,
                "manager": {
                    "outcome": "approved",
                    "details": "Approved after restart",
                    "requested_info": None,
                    "evidence": "The manager approved the refund.",
                    "case_id": None,
                },
            },
            "New refund for green tea": make_payload(
                refund={**base_live, "product": "green tea", "amount": 900}
            ),
            "The manager approved that refund.": {
                "reply": "Okay.",
                "action": "answer",
                "refund": None,
                "manager": {
                    "outcome": "approved",
                    "details": "Manager approved",
                    "requested_info": None,
                    "evidence": "The manager approved that refund.",
                    "case_id": None,
                },
            },
        }
        with mock.patch.object(
            module, "stream_gemini", fake_stream_factory(payloads)
        ):
            events, raised_error = collect_chat(service, "deny pending")
            deny_final = final_of(events)
            deny_id = deny_final["evaluation"]["id"] if deny_final else None
            events, raised_error = collect_chat(
                service, "The manager denied the refund."
            )
            deny_result = final_of(events)
            deny_record = next(
                r
                for r in json.loads(store_path.read_text(encoding="utf-8"))[
                    "refunds"
                ]
                if r["id"] == deny_id
            )
            check(
                "manager denial updates the same case to Reject",
                raised_error is None
                and deny_result is not None
                and deny_result["evaluation"] is not None
                and deny_result["evaluation"]["id"] == deny_id
                and deny_record["decision"] == "Reject"
                and deny_record["customer_reason"] == "Too salty"
                and deny_record["manager_review"]["status"] == "denied"
                and deny_record["manager_review"]["denied_at"]
                and len(
                    json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
                )
                == 1,
            )

            events, raised_error = collect_chat(service, "New refund for latte")
            resume_final = final_of(events)
            resume_id = (
                resume_final["evaluation"]["id"]
                if resume_final and resume_final.get("evaluation")
                else None
            )
            # Simulate a fresh backend/session resuming the pending case.
            resumed_service = ChatService(
                "test-key",
                "test-model",
                sop,
                RefundStore(store_path),
                config=test_config("test-model", None),
            )
            events, raised_error = collect_chat(
                resumed_service, "The manager approved the refund."
            )
            resume_result = final_of(events)
            resumed_record = next(
                r
                for r in json.loads(store_path.read_text(encoding="utf-8"))[
                    "refunds"
                ]
                if r["id"] == resume_id
            )
            check(
                "pending manager case resumes after restart without a second ID",
                raised_error is None
                and resume_result is not None
                and resume_result["evaluation"] is not None
                and resume_result["evaluation"]["id"] == resume_id
                and resumed_record["decision"] == "Approve"
                and resumed_record["manager_review"]["status"] == "approved"
                and len(
                    json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
                )
                == 2,
            )

            events, raised_error = collect_chat(
                service, "New refund for green tea"
            )
            override_final = final_of(events)
            override_id = (
                override_final["evaluation"]["id"]
                if override_final and override_final.get("evaluation")
                else None
            )
            # Corrupt/inject a pending record whose SOP rule 3 actually fails.
            store.update(override_id, {"opened": True})
            override_service = ChatService(
                "test-key",
                "test-model",
                sop,
                RefundStore(store_path),
                config=test_config("test-model", None),
            )
            events, raised_error = collect_chat(
                override_service, "The manager approved that refund."
            )
            override_result = final_of(events)
            override_record = next(
                r
                for r in json.loads(store_path.read_text(encoding="utf-8"))[
                    "refunds"
                ]
                if r["id"] == override_id
            )
            check(
                "manager approval cannot bypass failed SOP rules",
                raised_error is None
                and override_result is not None
                and override_record["decision"] == "Reject"
                and override_record["manager_review"]["sop_override_blocked"]
                is True
                and len(
                    json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
                )
                == 3,
            )

    # ---------- retry and model failover ----------
    def scripted_stream(scripts: dict[str, list[Any]], calls: list[str]):
        def fake_stream(api_key, model, system_instruction, contents, timeout=120):
            calls.append(model)
            queue = scripts.get(model) or []
            if not queue:
                raise GeminiError(
                    f"Unexpected call to {model}.", retryable=False
                )
            item = queue.pop(0)
            if isinstance(item, BaseException):
                raise item
            if isinstance(item, dict) and item.get("delta"):
                yield {"type": "delta", "text": item["delta"]}
            if isinstance(item, dict) and item.get("error"):
                raise item["error"]
            raw = item.get("raw", "") if isinstance(item, dict) else item
            if not isinstance(raw, str):
                raw = json.dumps(raw, ensure_ascii=False)
            extractor = ReplyStreamExtractor()
            for index in range(0, len(raw), 11):
                delta = extractor.feed(raw[index : index + 11])
                if delta:
                    yield {"type": "delta", "text": delta}
            yield {"type": "complete", "raw": raw}

        return fake_stream

    busy = GeminiError(
        "Gemini is busy right now (503).",
        503,
        retryable=True,
        kind="http",
    )

    with tempfile.TemporaryDirectory() as tmp:
        store_path = Path(tmp) / "refunds.json"
        failover_service = ChatService(
            "test-key",
            "primary-model",
            sop,
            RefundStore(store_path),
            config=test_config(
                "primary-model", "fallback-model", max_retries=1, base_delay=0.1
            ),
        )
        calls: list[str] = []
        sleep_calls: list[float] = []
        scripts = {
            "primary-model": [
                busy,
                {"raw": make_payload(reply="Primary recovered.")},
            ]
        }
        with mock.patch.object(
            module, "stream_gemini", scripted_stream(scripts, calls)
        ), mock.patch.object(
            time, "sleep", lambda delay: sleep_calls.append(delay)
        ):
            events, raised_error = collect_chat(
                failover_service, "retry success"
            )
            retry_final = final_of(events)
        check(
            "transient failure retries the primary with bounded backoff",
            raised_error is None
            and retry_final is not None
            and retry_final["reply"] == "Primary recovered."
            and retry_final["model"] == "primary-model"
            and calls == ["primary-model", "primary-model"]
            and "retrying" in status_states(events)
            and len(sleep_calls) == 1
            and 0 < sleep_calls[0] <= 1.0
            and not any(e.get("type") == "reset" for e in events),
        )

        calls = []
        scripts = {
            "primary-model": [busy, busy],
            "fallback-model": [
                {
                    "raw": make_payload(
                        refund={**base_live, "amount": 251},
                        reply="Fallback reply.",
                    )
                }
            ],
        }
        with mock.patch.object(
            module, "stream_gemini", scripted_stream(scripts, calls)
        ), mock.patch.object(time, "sleep", lambda *_: None):
            events, raised_error = collect_chat(
                failover_service, "switch fallback"
            )
            fallback_final = final_of(events)
            fallback_saved = json.loads(
                store_path.read_text(encoding="utf-8")
            )["refunds"]
        check(
            "exhausted retries switch to the fallback model",
            raised_error is None
            and fallback_final is not None
            and fallback_final["reply"] == "Fallback reply."
            and fallback_final["model"] == "fallback-model"
            and calls
            == ["primary-model", "primary-model", "fallback-model"]
            and "retrying" in status_states(events)
            and "switching" in status_states(events)
            and any(
                e.get("type") == "status"
                and e.get("state") == "switching"
                and e.get("from_model") == "primary-model"
                and e.get("model") == "fallback-model"
                for e in events
            )
            and fallback_saved[-1]["model"] == "fallback-model"
            and not any(e.get("type") == "reset" for e in events),
        )

        calls = []
        scripts = {
            "primary-model": [
                {
                    "delta": "PARTIAL PRIMARY",
                    "error": GeminiError(
                        "Gemini stopped before completing the response "
                        "(finish reason: MAX_TOKENS). The response above is "
                        "incomplete and no refund was evaluated.",
                        retryable=True,
                        kind="truncated",
                    ),
                }
            ],
            "fallback-model": [
                {
                    "raw": make_payload(
                        refund={**base_live, "amount": 252},
                        reply="Clean fallback reply.",
                    )
                }
            ],
        }
        with mock.patch.object(
            module, "stream_gemini", scripted_stream(scripts, calls)
        ), mock.patch.object(time, "sleep", lambda *_: None):
            events, raised_error = collect_chat(
                failover_service, "partial failover"
            )
            partial_final = final_of(events)
            partial_saved = json.loads(
                store_path.read_text(encoding="utf-8")
            )["refunds"]
        reset_indices = [
            index for index, event in enumerate(events) if event.get("type") == "reset"
        ]
        post_reset_text = ""
        if reset_indices:
            post_reset_text = "".join(
                event.get("text", "")
                for event in events[reset_indices[-1] + 1 :]
                if event.get("type") == "delta"
            )
        check(
            "partial failure emits reset and streams fallback without concatenation",
            raised_error is None
            and partial_final is not None
            and partial_final["reply"] == "Clean fallback reply."
            and partial_final["model"] == "fallback-model"
            and calls == ["primary-model", "fallback-model"]
            and len(reset_indices) == 1
            and post_reset_text == "Clean fallback reply."
            and "PARTIAL PRIMARY" not in partial_final["reply"]
            and "switching" in status_states(events)
            and partial_saved[-1]["model"] == "fallback-model"
            and len(partial_saved) == 3,
        )

        calls = []
        scripts = {
            "primary-model": [
                GeminiError(
                    "Gemini request failed (400): malformed request",
                    400,
                    retryable=False,
                    kind="http",
                )
            ],
            "fallback-model": [{"raw": make_payload()}],
        }
        with mock.patch.object(
            module, "stream_gemini", scripted_stream(scripts, calls)
        ), mock.patch.object(time, "sleep", lambda *_: None):
            events, raised_error = collect_chat(
                failover_service, "permanent error"
            )
        check(
            "permanent HTTP error aborts retries and failover",
            raised_error is not None
            and "400" in raised_error
            and calls == ["primary-model"]
            and "switching" not in status_states(events)
            and not any(e.get("type") == "final" for e in events),
        )

        calls = []
        scripts = {
            "primary-model": [{"raw": '{"reply":"Broken"'}],
            "fallback-model": [{"raw": make_payload()}],
        }
        with mock.patch.object(
            module, "stream_gemini", scripted_stream(scripts, calls)
        ), mock.patch.object(time, "sleep", lambda *_: None):
            events, raised_error = collect_chat(
                failover_service, "schema error"
            )
        check(
            "malformed JSON is not retried or failed over",
            raised_error is not None
            and "unreadable" in raised_error.lower()
            and calls == ["primary-model"]
            and "switching" not in status_states(events)
            and any(e.get("type") == "reset" for e in events)
            and not any(e.get("type") == "final" for e in events),
        )

        calls = []
        scripts = {
            "primary-model": [busy, busy],
            "fallback-model": [busy, busy],
        }
        history_before = len(failover_service.history)
        records_before = len(
            json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
        )
        with mock.patch.object(
            module, "stream_gemini", scripted_stream(scripts, calls)
        ), mock.patch.object(time, "sleep", lambda *_: None):
            events, raised_error = collect_chat(
                failover_service, "all models fail"
            )
        check(
            "all-model failure raises a clear error and saves nothing",
            raised_error is not None
            and "All configured Gemini models failed" in raised_error
            and "503" in raised_error
            and calls
            == [
                "primary-model",
                "primary-model",
                "fallback-model",
                "fallback-model",
            ]
            and not any(e.get("type") == "final" for e in events)
            and len(failover_service.history) == history_before
            and len(
                json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
            )
            == records_before,
        )

        calls = []
        partial_error = GeminiError(
            "Gemini stopped before completing the response. The response above "
            "is incomplete and no refund was evaluated.",
            retryable=True,
            kind="truncated",
        )
        scripts = {
            "primary-model": [{"delta": "P1", "error": partial_error}],
            "fallback-model": [{"delta": "P2", "error": partial_error}],
        }
        history_before = len(failover_service.history)
        with mock.patch.object(
            module, "stream_gemini", scripted_stream(scripts, calls)
        ), mock.patch.object(time, "sleep", lambda *_: None):
            events, raised_error = collect_chat(
                failover_service, "partial all fail"
            )
        check(
            "partial failure on every model resets twice and never finalizes",
            raised_error is not None
            and "All configured Gemini models failed" in raised_error
            and calls == ["primary-model", "fallback-model"]
            and sum(1 for e in events if e.get("type") == "reset") == 2
            and not any(e.get("type") == "final" for e in events)
            and len(failover_service.history) == history_before,
        )

        # A pending manager case must not be finalized by a failed stream.
        manager_pending_service = ChatService(
            "test-key",
            "primary-model",
            sop,
            RefundStore(store_path),
            config=test_config(
                "primary-model", "fallback-model", max_retries=0
            ),
        )
        pending_id_holder: dict[str, str] = {}
        pending_payload = make_payload(
            refund={**base_live, "product": "cocoa", "amount": 1000}
        )
        approval_payload = {
            "reply": "Manager approved the refund.",
            "action": "answer",
            "refund": None,
            "manager": {
                "outcome": "approved",
                "details": "Approved",
                "requested_info": None,
                "evidence": "The manager approved the refund.",
                "case_id": None,
            },
        }

        def pending_stream(api_key, model, system_instruction, contents, timeout=120):
            message = contents[-1]["parts"][0]["text"]
            raw = json.dumps(
                pending_payload if message == "create pending" else approval_payload,
                ensure_ascii=False,
            )
            extractor = ReplyStreamExtractor()
            for index in range(0, len(raw), 7):
                delta = extractor.feed(raw[index : index + 7])
                if delta:
                    yield {"type": "delta", "text": delta}
            if message == "create pending":
                yield {"type": "complete", "raw": raw}
                return
            raise GeminiError(
                "The connection to Gemini was interrupted while streaming.",
                retryable=True,
                kind="network",
            )

        with mock.patch.object(module, "stream_gemini", pending_stream):
            events, raised_error = collect_chat(
                manager_pending_service, "create pending"
            )
            created = final_of(events)
            if created and created.get("evaluation"):
                pending_id_holder["id"] = created["evaluation"]["id"]
            before_record = next(
                r
                for r in json.loads(store_path.read_text(encoding="utf-8"))[
                    "refunds"
                ]
                if r["id"] == pending_id_holder.get("id")
            )
            events, raised_error = collect_chat(
                manager_pending_service, "The manager approved the refund."
            )
            after_record = next(
                r
                for r in json.loads(store_path.read_text(encoding="utf-8"))[
                    "refunds"
                ]
                if r["id"] == pending_id_holder.get("id")
            )
            check(
                "failed/interrupted SSE never finalizes a pending manager case",
                raised_error is not None
                and pending_id_holder.get("id") in manager_pending_service.pending_cases
                and before_record["decision"] == "Ask manager"
                and after_record["decision"] == "Ask manager"
                and after_record["manager_review"]["status"] == "pending"
                and any(e.get("type") == "reset" for e in events)
                and not any(e.get("type") == "final" for e in events),
            )

    # ---------- HTTP endpoints ----------
    with tempfile.TemporaryDirectory() as tmp:
        store_path = Path(tmp) / "refunds.json"
        service = ChatService(
            "test-key",
            "test-model",
            sop,
            RefundStore(store_path),
            config=test_config("test-model", None),
        )
        token = "self-test-token"
        payloads = {
            "stream approve": make_payload(),
            "stream error": (
                "delta-error",
                "Checking",
                "Gemini stopped before completing the response "
                "(finish reason: MAX_TOKENS). The response above is incomplete and "
                "no refund was evaluated. Please try again.",
            ),
            "hello": {
                "reply": "Hi there.",
                "action": "answer",
                "refund": None,
                "manager": no_manager(),
            },
        }
        server = BackendServer(
            ("127.0.0.1", 0), service, token, "test-model", "test-sop"
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_address[1]}"

        def post(path: str, body: dict[str, Any] | bytes, auth: str = token):
            raw_body = (
                body
                if isinstance(body, bytes)
                else json.dumps(body, ensure_ascii=False).encode("utf-8")
            )
            request = urllib.request.Request(
                base_url + path,
                data=raw_body,
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "X-Refund-Token": auth,
                },
            )
            return urllib.request.urlopen(request, timeout=5)

        try:
            with mock.patch.object(
                module, "stream_gemini", fake_stream_factory(payloads)
            ):
                try:
                    post("/chat/stream", {"message": "hello"}, auth="wrong")
                    auth_ok = False
                except urllib.error.HTTPError as exc:
                    auth_ok = (
                        exc.code == 401
                        and json.loads(exc.read().decode("utf-8"))["error"]
                        == "Unauthorized"
                    )
                check("stream endpoint enforces auth", auth_ok)

                try:
                    post("/chat/stream", {"message": "   "})
                    validation_ok = False
                except urllib.error.HTTPError as exc:
                    validation_ok = (
                        exc.code == 400
                        and "empty"
                        in json.loads(exc.read().decode("utf-8"))["error"].lower()
                    )
                check("stream endpoint validates message like /chat", validation_ok)

                with post("/chat/stream", {"message": "stream error"}) as response:
                    error_body = response.read()
                error_parser = SSEParser()
                error_events = error_parser.feed(error_body) + error_parser.finish()
                check(
                    "stream endpoint emits status, delta, reset, then error",
                    [e["event"] for e in error_events]
                    == ["status", "delta", "reset", "error"]
                    and "incomplete"
                    in json.loads(error_events[-1]["data"])["error"].lower()
                    and "no refund was evaluated"
                    in json.loads(error_events[-1]["data"])["error"].lower()
                    and not store_path.exists()
                    and len(service.history) == 0,
                )

                with post("/chat/stream", {"message": "stream approve"}) as response:
                    status_ok = response.status == 200
                    headers = response.headers
                    content_type = headers.get("Content-Type", "")
                    cache_control = headers.get("Cache-Control", "")
                    accel = headers.get("X-Accel-Buffering", "")
                    body = response.read()
                stream_parser = SSEParser()
                stream_events = stream_parser.feed(body) + stream_parser.finish()
                delta_text = "".join(
                    json.loads(e["data"]).get("text", "")
                    for e in stream_events
                    if e["event"] == "delta"
                )
                final_payloads = [
                    json.loads(e["data"])
                    for e in stream_events
                    if e["event"] == "final"
                ]
                final = final_payloads[0] if len(final_payloads) == 1 else None
                check(
                    "stream endpoint sends SSE headers, status, deltas, and final",
                    status_ok
                    and "text/event-stream" in content_type
                    and "charset=utf-8" in content_type.lower()
                    and "no-cache" in cache_control
                    and accel == "no"
                    and any(e["event"] == "status" for e in stream_events)
                    and delta_text == "Checking that against the SOP."
                    and final is not None
                    and final["reply"] == "Checking that against the SOP."
                    and final["action"] == "evaluate"
                    and final["evaluation"]["decision"] == "Approve"
                    and final["model"] == "test-model"
                    and len(
                        json.loads(store_path.read_text(encoding="utf-8"))["refunds"]
                    )
                    == 1,
                )

                with post("/chat", {"message": "hello"}) as response:
                    chat_data = json.loads(response.read().decode("utf-8"))
                check(
                    "/chat endpoint still returns final JSON payload",
                    chat_data.get("reply") == "Hi there."
                    and chat_data.get("action") == "answer"
                    and chat_data.get("evaluation") is None
                    and chat_data.get("model") == "test-model",
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    if failures:
        print(f"\n{failures} chatbot self-test(s) failed.")
        return 1
    print("\nAll chatbot self-tests passed.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="chatbot_refund.py",
        description=(
            "Chai Corner Café refund chatbot — NieR: Automata themed React Ink "
            "terminal UI powered by Gemini and the Cafe refund SOP."
        ),
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run offline SOP/extraction/storage checks and exit.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help=(
            "Primary Gemini model (default: env GEMINI_PRIMARY_MODEL / "
            f"GEMINI_MODEL or {DEFAULT_PRIMARY_MODEL})."
        ),
    )
    parser.add_argument(
        "--fallback-model",
        default=None,
        help=(
            "Fallback Gemini model (default: env GEMINI_FALLBACK_MODEL or "
            f"{DEFAULT_FALLBACK_MODEL}; use empty string to disable)."
        ),
    )
    args = parser.parse_args(argv)

    if args.self_test:
        return run_self_test()

    load_dotenv(ENV_FILE)
    api_key = os.environ.get("API_KEY", "").strip()
    if not api_key:
        print(
            "Error: API_KEY is missing. Add `API_KEY=...` to .env in the project folder.",
            file=sys.stderr,
        )
        return 2
    try:
        config = load_failover_config(
            primary_model=args.model,
            fallback_model=args.fallback_model,
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return run_ui(api_key, config)


if __name__ == "__main__":
    sys.exit(main())
