#!/usr/bin/env python3
"""Chai Corner Café - Refund Decision Tool.

A small CLI that evaluates a customer refund request against the
"Chai Corner Café - Standard Operating Procedure: Customer Refunds".
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from enum import Enum


REFUND_WINDOW_DAYS = 7
MANAGER_APPROVAL_THRESHOLD = Decimal("500")
DATE_FORMAT = "%Y-%m-%d"
PAYMENT_METHODS = ("cash", "upi")


class Decision(str, Enum):
    APPROVE = "Approve"
    REJECT = "Reject"
    ASK_MANAGER = "Ask manager"


@dataclass(frozen=True)
class RefundRequest:
    purchase_date: date
    request_date: date
    has_bill: bool
    opened: bool
    amount: Decimal
    payment_method: str


@dataclass(frozen=True)
class RuleResult:
    ok: bool
    message: str


@dataclass(frozen=True)
class RefundOutcome:
    decision: Decision
    reasons: list[str]
    checks: list[RuleResult]

    @property
    def refund_method_note(self) -> str:
        if self.decision == Decision.REJECT:
            return "No refund will be issued."
        return "Refunds are paid back the same way the customer paid (cash or UPI)."


def parse_date(value: str) -> date:
    """Parse a date in YYYY-MM-DD format."""
    try:
        return datetime.strptime(value.strip(), DATE_FORMAT).date()
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Invalid date '{value}'. Use YYYY-MM-DD (e.g. 2026-12-18)."
        ) from exc


def parse_amount(value: str) -> Decimal:
    """Parse a non-negative INR amount."""
    raw = value.strip().replace(",", "").replace("₹", "")
    try:
        amount = Decimal(raw)
    except (InvalidOperation, ValueError) as exc:
        raise argparse.ArgumentTypeError(
            f"Invalid amount '{value}'. Use a number like 250 or 499.50."
        ) from exc
    if amount < 0:
        raise argparse.ArgumentTypeError("Amount cannot be negative.")
    # Normalize to paisa precision when possible.
    return amount.quantize(Decimal("0.01")) if amount.as_tuple().exponent < -2 else amount


def parse_bool(value: str) -> bool:
    """Parse a yes/no style boolean."""
    normalized = value.strip().lower()
    if normalized in {"y", "yes", "true", "1"}:
        return True
    if normalized in {"n", "no", "false", "0"}:
        return False
    raise argparse.ArgumentTypeError("Please answer with yes or no.")


def parse_payment_method(value: str) -> str:
    normalized = value.strip().lower()
    if normalized not in PAYMENT_METHODS:
        raise argparse.ArgumentTypeError(
            f"Invalid payment method '{value}'. Choose cash or upi."
        )
    return normalized


def days_since_purchase(request: RefundRequest) -> int:
    return (request.request_date - request.purchase_date).days


def evaluate_refund(request: RefundRequest) -> RefundOutcome:
    """Evaluate a refund request against the SOP.

    Rules:
    1. A refund is allowed only within 7 days of purchase.
    2. The customer must show the bill.
    3. Food or drink that has been opened gets no refund.
    4. Refunds above ₹500 need manager approval.

    Decision:
      - If any of rules 1 to 3 fails: Reject.
      - If rules 1 to 3 pass and the amount is above ₹500: Ask manager.
      - Otherwise: Approve.
    """
    reasons: list[str] = []
    checks: list[RuleResult] = []

    days = days_since_purchase(request)
    if request.request_date < request.purchase_date:
        checks.append(
            RuleResult(False, "Request date is before purchase date (invalid).")
        )
        reasons.append("Request date cannot be before the purchase date.")
    else:
        within_window = days <= REFUND_WINDOW_DAYS
        checks.append(
            RuleResult(
                within_window,
                (
                    f"Within {REFUND_WINDOW_DAYS}-day refund window "
                    f"({days} day(s) since purchase)."
                    if within_window
                    else f"Outside {REFUND_WINDOW_DAYS}-day refund window "
                    f"({days} day(s) since purchase)."
                ),
            )
        )
        if not within_window:
            reasons.append(
                f"Refund requested {days} day(s) after purchase; limit is {REFUND_WINDOW_DAYS} days."
            )

    checks.append(
        RuleResult(
            request.has_bill,
            "Bill shown by customer." if request.has_bill else "Bill not shown by customer.",
        )
    )
    if not request.has_bill:
        reasons.append("Customer did not show the bill.")

    checks.append(
        RuleResult(
            not request.opened,
            "Item is unopened." if not request.opened else "Item has been opened.",
        )
    )
    if request.opened:
        reasons.append("Opened food or drink is not eligible for a refund.")

    rules_1_to_3_pass = all(check.ok for check in checks)
    needs_manager = request.amount > MANAGER_APPROVAL_THRESHOLD
    checks.append(
        RuleResult(
            not needs_manager,
            (
                f"Amount ₹{request.amount} is above ₹{MANAGER_APPROVAL_THRESHOLD}; manager approval required."
                if needs_manager
                else f"Amount ₹{request.amount} does not require manager approval."
            ),
        )
    )

    if not rules_1_to_3_pass:
        decision = Decision.REJECT
    elif needs_manager:
        decision = Decision.ASK_MANAGER
        reasons.append(
            f"Amount ₹{request.amount} exceeds ₹{MANAGER_APPROVAL_THRESHOLD} and needs manager approval."
        )
    else:
        decision = Decision.APPROVE
        reasons.append("All SOP checks passed.")

    return RefundOutcome(decision=decision, reasons=reasons, checks=checks)


def prompt(text: str, parser, default: str | None = None) -> object:
    """Prompt until a valid value is provided."""
    while True:
        suffix = f" [{default}]" if default is not None else ""
        raw = input(f"{text}{suffix}: ").strip()
        if not raw and default is not None:
            raw = default
        try:
            return parser(raw)
        except argparse.ArgumentTypeError as exc:
            print(f"  {exc}")


def prompt_for_request(today: date | None = None) -> RefundRequest:
    today = today or date.today()
    print("Chai Corner Café - Refund Checker")
    print("Enter refund request details.\n")

    purchase_date = prompt("Purchase date (YYYY-MM-DD)", parse_date)
    request_date = prompt("Request date (YYYY-MM-DD)", parse_date, default=today.isoformat())
    has_bill = prompt("Customer has bill? (yes/no)", parse_bool)
    opened = prompt("Item opened/consumed? (yes/no)", parse_bool)
    amount = prompt("Refund amount in INR (e.g. 250)", parse_amount)
    payment_method = prompt("Original payment method (cash/upi)", parse_payment_method)

    return RefundRequest(
        purchase_date=purchase_date,  # type: ignore[arg-type]
        request_date=request_date,  # type: ignore[arg-type]
        has_bill=has_bill,  # type: ignore[arg-type]
        opened=opened,  # type: ignore[arg-type]
        amount=amount,  # type: ignore[arg-type]
        payment_method=payment_method,  # type: ignore[arg-type]
    )


def format_outcome(request: RefundRequest, outcome: RefundOutcome) -> str:
    lines: list[str] = []
    lines.append("")
    lines.append("=== Refund Decision ===")
    lines.append(f"Decision: {outcome.decision.value}")
    lines.append("")
    lines.append("Request:")
    lines.append(f"  Purchase date: {request.purchase_date.isoformat()}")
    lines.append(f"  Request date:  {request.request_date.isoformat()}")
    lines.append(f"  Days since purchase: {days_since_purchase(request)}")
    lines.append(f"  Bill shown:    {'yes' if request.has_bill else 'no'}")
    lines.append(f"  Item opened:   {'yes' if request.opened else 'no'}")
    lines.append(f"  Amount:        ₹{request.amount}")
    lines.append(f"  Paid via:      {request.payment_method}")
    lines.append("")
    lines.append("Checks:")
    for check in outcome.checks:
        marker = "PASS" if check.ok else "FAIL"
        lines.append(f"  [{marker}] {check.message}")
    lines.append("")
    lines.append("Reasons:")
    for reason in outcome.reasons:
        lines.append(f"  - {reason}")
    lines.append("")
    lines.append(f"Note: {outcome.refund_method_note}")
    if outcome.decision == Decision.APPROVE:
        lines.append(
            f"Action: Issue refund of ₹{request.amount} via {request.payment_method}."
        )
    elif outcome.decision == Decision.ASK_MANAGER:
        lines.append("Action: Escalate to manager for approval before issuing refund.")
    else:
        lines.append("Action: Do not issue a refund. Explain the reason to the customer.")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="refund.py",
        description=(
            "Evaluate a Chai Corner Café refund request against the refund SOP. "
            "Run with no arguments for interactive mode."
        ),
    )
    parser.add_argument("--purchase-date", type=parse_date, help="Purchase date (YYYY-MM-DD).")
    parser.add_argument(
        "--request-date",
        type=parse_date,
        default=date.today(),
        help="Request date (YYYY-MM-DD). Defaults to today.",
    )
    parser.add_argument("--bill", type=parse_bool, help="Customer showed the bill (yes/no).")
    parser.add_argument(
        "--opened",
        type=parse_bool,
        help="Food/drink was opened or consumed (yes/no).",
    )
    parser.add_argument("--amount", type=parse_amount, help="Refund amount in INR.")
    parser.add_argument(
        "--payment-method",
        type=parse_payment_method,
        choices=PAYMENT_METHODS,
        help="Original payment method.",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run built-in SOP scenario checks and exit.",
    )
    return parser


def request_from_args(args: argparse.Namespace) -> RefundRequest | None:
    values = {
        "purchase_date": args.purchase_date,
        "has_bill": args.bill,
        "opened": args.opened,
        "amount": args.amount,
        "payment_method": args.payment_method,
    }
    provided = [name for name, value in values.items() if value is not None]
    if not provided:
        return None
    missing = [name for name, value in values.items() if value is None]
    if missing:
        flags = ", ".join("--" + name.replace("_", "-") for name in missing)
        raise SystemExit(f"Missing required arguments: {flags}")
    return RefundRequest(
        purchase_date=args.purchase_date,
        request_date=args.request_date,
        has_bill=args.bill,
        opened=args.opened,
        amount=args.amount,
        payment_method=args.payment_method,
    )


def run_self_test() -> int:
    """Basic sanity checks derived from the SOP."""
    cases = [
        (
            "approve-simple",
            RefundRequest(date(2026, 12, 15), date(2026, 12, 18), True, False, Decimal("200"), "cash"),
            Decision.APPROVE,
        ),
        (
            "reject-no-bill",
            RefundRequest(date(2026, 12, 15), date(2026, 12, 18), False, False, Decimal("200"), "upi"),
            Decision.REJECT,
        ),
        (
            "reject-opened",
            RefundRequest(date(2026, 12, 15), date(2026, 12, 18), True, True, Decimal("200"), "cash"),
            Decision.REJECT,
        ),
        (
            "reject-late",
            RefundRequest(date(2026, 12, 1), date(2026, 12, 18), True, False, Decimal("200"), "upi"),
            Decision.REJECT,
        ),
        (
            "manager-over-500",
            RefundRequest(date(2026, 12, 17), date(2026, 12, 18), True, False, Decimal("501"), "upi"),
            Decision.ASK_MANAGER,
        ),
        (
            "approve-exactly-500",
            RefundRequest(date(2026, 12, 17), date(2026, 12, 18), True, False, Decimal("500"), "cash"),
            Decision.APPROVE,
        ),
        (
            "approve-7-days",
            RefundRequest(date(2026, 12, 11), date(2026, 12, 18), True, False, Decimal("100"), "cash"),
            Decision.APPROVE,
        ),
        (
            "reject-8-days",
            RefundRequest(date(2026, 12, 10), date(2026, 12, 18), True, False, Decimal("100"), "cash"),
            Decision.REJECT,
        ),
    ]

    failures = 0
    for name, request, expected in cases:
        outcome = evaluate_refund(request)
        status = "PASS" if outcome.decision == expected else "FAIL"
        print(f"[{status}] {name}: expected {expected.value}, got {outcome.decision.value}")
        if outcome.decision != expected:
            failures += 1

    if failures:
        print(f"\n{failures} self-test(s) failed.")
        return 1
    print(f"\nAll {len(cases)} self-tests passed.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.self_test:
        return run_self_test()

    request = request_from_args(args)
    if request is None:
        try:
            request = prompt_for_request()
        except (KeyboardInterrupt, EOFError):
            print("\nCancelled.")
            return 130

    outcome = evaluate_refund(request)
    print(format_outcome(request, outcome))
    return 0


if __name__ == "__main__":
    sys.exit(main())
