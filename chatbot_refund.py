#!/usr/bin/env python3
"""Chai Corner Café - Refund Chatbot (React Ink UI + Gemini).

Launches a NieR: Automata themed React Ink terminal UI and serves it from a
local Python backend. The backend:

  * reads the refund SOP from "Cafe refund SOP.pdf" (source of truth),
  * reuses refund.py's deterministic SOP evaluation logic,
  * talks to the Gemini API (default model: gemini-3.5-flash-lite) with the
    API_KEY loaded from .env, and
  * appends every evaluated refund to refunds.json.

Run:
    ./refund_venv/bin/python chatbot_refund.py
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from refund import (  # noqa: E402  (local module, reuses SOP logic)
    Decision,
    RefundRequest,
    evaluate_refund,
    parse_amount,
    parse_date,
    parse_payment_method,
)

SOP_PDF = SCRIPT_DIR / "Cafe refund SOP.pdf"
ENV_FILE = SCRIPT_DIR / ".env"
UI_DIR = SCRIPT_DIR / "ink_chat"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_REFUNDS_FILE = SCRIPT_DIR / "refunds.json"
MAX_MESSAGE_CHARS = 6000
MAX_HISTORY_CONTENTS = 40
RETRY_DELAYS = (1.2, 2.5, 4.0)
RATE_LIMIT_DELAYS = (4.0, 10.0, 18.0)
RETRYABLE_STATUS = {429, 500, 502, 503, 504}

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
                "purchase_date": {"type": "STRING", "nullable": True},
                "request_date": {"type": "STRING", "nullable": True},
                "bill_shown": {"type": "BOOLEAN", "nullable": True},
                "opened": {"type": "BOOLEAN", "nullable": True},
                "amount": {"type": "NUMBER", "nullable": True},
                "payment_method": {"type": "STRING", "nullable": True},
            },
            "required": [
                "purchase_date",
                "request_date",
                "bill_shown",
                "opened",
                "amount",
                "payment_method",
            ],
        },
    },
    "required": ["reply", "action", "refund"],
}


class GeminiError(Exception):
    """User-facing error raised for Gemini API failures."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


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


def build_record(request: RefundRequest, outcome: Any, model: str) -> dict[str, Any]:
    now = datetime.now().astimezone()
    return {
        "id": f"RF-{now:%Y%m%d}-{uuid.uuid4().hex[:6].upper()}",
        "created_at": now.isoformat(timespec="seconds"),
        "purchase_date": request.purchase_date.isoformat(),
        "request_date": request.request_date.isoformat(),
        "days_since_purchase": (request.request_date - request.purchase_date).days,
        "bill_shown": request.has_bill,
        "opened": request.opened,
        "amount": amount_to_json(request.amount),
        "currency": "INR",
        "payment_method": request.payment_method,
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


@dataclass
class ExtractionResult:
    request: RefundRequest | None
    missing: list[str]
    invalid: list[str]
    draft: dict[str, Any]
    signature: tuple[str, ...] | None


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

    purchase_raw = _optional_text(raw.get("purchase_date"))
    request_raw = _optional_text(raw.get("request_date"))
    bill = raw.get("bill_shown") if isinstance(raw.get("bill_shown"), bool) else None
    opened = raw.get("opened") if isinstance(raw.get("opened"), bool) else None
    payment_raw = _optional_text(raw.get("payment_method"))
    amount_raw = raw.get("amount")

    draft: dict[str, Any] = {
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
    )


class RefundStore:
    """Append-only JSON log of evaluated refunds (refunds.json)."""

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

    def append(self, record: dict[str, Any]) -> None:
        with self.lock:
            data = self._load_unlocked()
            data["refunds"].append(record)
            data["updated_at"] = record["created_at"]
            tmp_path = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
            tmp_path.write_text(
                json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            os.replace(tmp_path, self.path)


def build_system_instruction(
    sop_text: str,
    today: date,
    processed: list[str],
) -> str:
    processed_block = ""
    if processed:
        lines = "\n".join(f"- {item}" for item in processed[-8:])
        processed_block = (
            "\nRefunds already evaluated and logged in this session "
            "(do NOT re-evaluate these unless the staff supplies a NEW refund "
            "request or explicitly changes its details):\n"
            f"{lines}\n"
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
{processed_block}
Your job:
1. Answer staff questions about the refund SOP clearly and briefly.
2. Collect one refund request at a time and extract it into `refund`:
   - purchase_date: YYYY-MM-DD or null
   - request_date: YYYY-MM-DD; use today unless the staff specifies another request date
   - bill_shown: true/false or null (did the customer show the bill?)
   - opened: true/false or null (was the food/drink opened or consumed?)
   - amount: number in INR or null (strip ₹ and commas)
   - payment_method: "cash", "upi", or null (case-insensitive; other methods -> null)
3. Fill fields only from what the staff actually said. Never guess bill_shown or
   opened. Reasonable inferences are fine: "has the bill" -> bill_shown=true,
   "not opened"/"sealed" -> opened=false, "paid by UPI" -> payment_method="upi",
   "today" -> today's date. Do not ask for request_date because it defaults to today.
4. If details are missing, set action="ask" and ask for only the missing details in
   at most two short questions.
5. When ALL six fields are known (request_date defaults to today), set
   action="evaluate". Keep `reply` to one short transition sentence such as
   "Checking that against the SOP." Do NOT state the final Approve/Reject/Ask manager
   verdict; the system computes and displays it from the SOP.
6. For policy questions, greetings, or anything that is not a refund to evaluate, set
   action="answer" (refund fields may be null) and answer briefly from the SOP.
7. When a new refund request starts, only include the new request's details; do not
   carry over details from a previously processed refund. When the staff completes or
   corrects the current request, include all current details.
8. Keep replies concise (1-3 sentences), plain text, no Markdown tables or headings.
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


def call_gemini(
    api_key: str,
    model: str,
    system_instruction: str,
    contents: list[dict[str, Any]],
    timeout: int = 120,
) -> str:
    """Call Gemini generateContent with structured JSON output and retries."""
    model_id = model.strip()
    if model_id.startswith("models/"):
        model_id = model_id[len("models/") :]
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{urllib.parse.quote(model_id, safe='')}:generateContent"
    )
    payload = {
        "systemInstruction": {"parts": [{"text": system_instruction}]},
        "contents": contents,
        "generationConfig": {
            "temperature": 0.15,
            "responseMimeType": "application/json",
            "responseSchema": RESPONSE_SCHEMA,
        },
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    attempts = len(RETRY_DELAYS) + 1
    raw_response = ""
    for attempt in range(attempts):
        request = urllib.request.Request(
            url,
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw_response = response.read().decode("utf-8")
            break
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            detail = _gemini_error_detail(body)
            debug_log(f"Gemini HTTP {exc.code}", body)
            if exc.code in RETRYABLE_STATUS and attempt < attempts - 1:
                delay = (
                    RATE_LIMIT_DELAYS[attempt]
                    if exc.code == 429
                    else RETRY_DELAYS[attempt]
                )
                time.sleep(delay)
                continue
            if exc.code == 429:
                raise GeminiError(
                    "Gemini rate limit reached (429). The free tier allows a limited "
                    "number of requests per minute — wait about 30 seconds and try again.",
                    exc.code,
                ) from exc
            if exc.code in (401, 403):
                raise GeminiError(
                    "Gemini rejected the API key. Check API_KEY in .env.",
                    exc.code,
                ) from exc
            if exc.code == 404:
                raise GeminiError(
                    f"Gemini model '{model_id}' is not available for this API key.",
                    exc.code,
                ) from exc
            if exc.code in RETRYABLE_STATUS:
                raise GeminiError(
                    f"Gemini is busy right now ({exc.code}). Please try again in a moment.",
                    exc.code,
                ) from exc
            raise GeminiError(
                f"Gemini request failed ({exc.code}): {detail}",
                exc.code,
            ) from exc
        except TimeoutError as exc:
            debug_log("Gemini timeout", repr(exc))
            raise GeminiError(
                "Gemini timed out. The free tier can be slow under load — "
                "please try again in a moment."
            ) from exc
        except urllib.error.URLError as exc:
            debug_log("Gemini network error", repr(exc))
            if isinstance(exc.reason, TimeoutError):
                raise GeminiError(
                    "Gemini timed out. The free tier can be slow under load — "
                    "please try again in a moment."
                ) from exc
            if attempt < attempts - 1:
                time.sleep(RETRY_DELAYS[attempt])
                continue
            raise GeminiError(
                "Could not reach the Gemini API. Check your internet connection and retry."
            ) from exc
        except OSError as exc:
            debug_log("Gemini network error", repr(exc))
            if attempt < attempts - 1:
                time.sleep(RETRY_DELAYS[attempt])
                continue
            raise GeminiError(
                "Could not reach the Gemini API. Check your internet connection and retry."
            ) from exc

    try:
        response_json = json.loads(raw_response)
    except json.JSONDecodeError as exc:
        debug_log("Gemini invalid JSON envelope", raw_response)
        raise GeminiError("Gemini returned an invalid response. Please try again.") from exc

    candidates = response_json.get("candidates") or []
    if not candidates:
        feedback = response_json.get("promptFeedback") or {}
        reason = feedback.get("blockReason") or "no candidates returned"
        raise GeminiError(f"Gemini returned no response ({reason}). Please rephrase and retry.")
    candidate = candidates[0]
    finish_reason = candidate.get("finishReason")
    parts = (candidate.get("content") or {}).get("parts") or []
    texts = [
        part.get("text", "")
        for part in parts
        if not part.get("thought") and isinstance(part.get("text"), str)
    ]
    text = "".join(texts).strip()
    if not text:
        raise GeminiError(
            f"Gemini returned an empty response (finish reason: {finish_reason or 'unknown'})."
        )
    return text


def follow_up_reply(missing: list[str], invalid: list[str]) -> str:
    parts: list[str] = []
    if missing:
        parts.append("Before I can check the SOP, please tell me: " + "; ".join(missing) + ".")
    if invalid:
        parts.append("I couldn't use these details: " + "; ".join(invalid) + ".")
    return " ".join(parts) or "Could you share a few more details about the refund?"


class ChatService:
    """Conversation + SOP evaluation service backing one chatbot session."""

    def __init__(
        self,
        api_key: str,
        model: str,
        sop_text: str,
        store: RefundStore,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.sop_text = sop_text
        self.store = store
        self.lock = threading.Lock()
        self.history: list[dict[str, Any]] = []
        self.saved_by_signature: dict[tuple[str, ...], dict[str, Any]] = {}
        self.processed: list[str] = []

    def reset(self) -> None:
        with self.lock:
            self.history = []
            self.saved_by_signature = {}
            self.processed = []

    def _generate_with_retry(
        self,
        system_instruction: str,
        contents: list[dict[str, Any]],
    ) -> dict[str, Any]:
        last_error: Exception | None = None
        for _ in range(2):
            text = call_gemini(self.api_key, self.model, system_instruction, contents)
            try:
                return _parse_model_json(text)
            except (json.JSONDecodeError, ValueError) as exc:
                last_error = exc
                debug_log("Unparseable model JSON", text)
        raise GeminiError(
            "Gemini returned an unreadable response. Please try again."
        ) from last_error

    def chat(self, message: str) -> dict[str, Any]:
        with self.lock:
            today = date.today()
            system_instruction = build_system_instruction(
                self.sop_text, today, self.processed
            )
            contents = list(self.history) + [
                {"role": "user", "parts": [{"text": message}]}
            ]
            parsed = self._generate_with_retry(system_instruction, contents)

            raw_reply = parsed.get("reply")
            reply = raw_reply.strip() if isinstance(raw_reply, str) else ""
            action = parsed.get("action") if isinstance(parsed.get("action"), str) else "ask"
            if action not in {"evaluate", "ask", "answer"}:
                action = "ask"

            extraction = parse_extraction(parsed.get("refund"), today)
            evaluation: dict[str, Any] | None = None
            effective_action = action

            if action == "evaluate":
                if (
                    extraction.missing
                    or extraction.invalid
                    or extraction.request is None
                    or extraction.signature is None
                ):
                    reply = follow_up_reply(extraction.missing, extraction.invalid)
                    effective_action = "ask"
                elif extraction.signature in self.saved_by_signature:
                    existing = self.saved_by_signature[extraction.signature]
                    reply = (
                        "This refund was already checked in this session — "
                        f"{existing['decision']}. {existing['action']} "
                        f"(Logged as {existing['id']} in {self.store.path.name}.)"
                    )
                    effective_action = "answer"
                else:
                    request = extraction.request
                    outcome = evaluate_refund(request)
                    record = build_record(request, outcome, self.model)
                    try:
                        self.store.append(record)
                    except RuntimeError as exc:
                        raise GeminiError(str(exc)) from exc
                    self.saved_by_signature[extraction.signature] = record
                    self.processed.append(
                        f"{record['id']}: ₹{format_inr(request.amount)} via "
                        f"{record['payment_method']}, purchased {record['purchase_date']} "
                        f"-> {record['decision']} ({record['action']})"
                    )
                    evaluation = record
                    if not reply:
                        reply = "Checked against the Cafe refund SOP."
            elif not reply:
                reply = "How can I help with a refund?"

            model_text = json.dumps(parsed, ensure_ascii=False)
            if evaluation is not None:
                model_text += (
                    f"\n[SYSTEM RECORD: Refund {evaluation['id']} evaluated against the SOP "
                    f"and saved. Decision: {evaluation['decision']}. "
                    f"Action: {evaluation['action']}]"
                )
            self.history.append({"role": "user", "parts": [{"text": message}]})
            self.history.append({"role": "model", "parts": [{"text": model_text}]})
            if len(self.history) > MAX_HISTORY_CONTENTS:
                self.history = self.history[-MAX_HISTORY_CONTENTS:]

            return {
                "reply": reply,
                "action": effective_action,
                "draft": extraction.draft,
                "evaluation": evaluation,
                "model": self.model,
            }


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
                    "sop_source": self.server.sop_source,
                },
            )
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._authorized():
            return
        path = self.path.split("?", 1)[0]
        if path == "/reset":
            self.server.service.reset()
            self._send_json(200, {"ok": True})
            return
        if path != "/chat":
            self._send_json(404, {"error": "Not found"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        if length <= 0 or length > 128 * 1024:
            self._send_json(400, {"error": "Invalid request body."})
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"error": "Invalid JSON body."})
            return
        message = payload.get("message") if isinstance(payload, dict) else None
        if not isinstance(message, str) or not message.strip():
            self._send_json(400, {"error": "Message cannot be empty."})
            return
        if len(message) > MAX_MESSAGE_CHARS:
            self._send_json(
                400,
                {"error": f"Message is too long (max {MAX_MESSAGE_CHARS} characters)."},
            )
            return

        try:
            result = self.server.service.chat(message.strip())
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


def run_ui(api_key: str, model: str) -> int:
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
    service = ChatService(api_key, model, sop_text, store)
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

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        store = RefundStore(Path(tmp) / "refunds.json")
        if extraction.request is not None:
            outcome = evaluate_refund(extraction.request)
            record = build_record(extraction.request, outcome, DEFAULT_MODEL)
            store.append(record)
            data = json.loads((Path(tmp) / "refunds.json").read_text(encoding="utf-8"))
            check(
                "refund saved to refunds.json",
                len(data.get("refunds", [])) == 1
                and data["refunds"][0]["decision"] == "Approve"
                and data["refunds"][0]["amount"] == 250,
            )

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
        help=f"Gemini model to use (default: env GEMINI_MODEL or {DEFAULT_MODEL}).",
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
    model = (args.model or os.environ.get("GEMINI_MODEL") or DEFAULT_MODEL).strip()
    if not model:
        model = DEFAULT_MODEL
    return run_ui(api_key, model)


if __name__ == "__main__":
    sys.exit(main())
