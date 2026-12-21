# Agents / Project Guide

## Project
**Name:** Chai Corner Café Refund Checker  
**Source of truth:** `Cafe refund SOP.pdf` (Chai Corner Café — Standard Operating Procedure: Customer Refunds)  
**Main artifact:** `refund.py` (single-file CLI tool)

This project implements the café's refund SOP as a small, auditable decision tool. It is intentionally simple: one Python file, no third-party dependencies, and a local virtual environment.

## SOP (implemented)
**Purpose:** Tell staff when a customer gets a refund.

**Refund rules**
1. A refund is allowed only within 7 days of purchase.
2. The customer must show the bill.
3. Food or drink that has been opened gets no refund.
4. Refunds above ₹500 need manager approval.

**Decision logic**
- If any of rules 1 to 3 fails: **Reject**.
- If rules 1 to 3 pass and the amount is above ₹500: **Ask manager**.
- Otherwise: **Approve**.

**Payment note:** Refunds are paid back the same way the customer paid (cash or UPI).

## Repository Structure
```text
refund-checker/
├── Cafe refund SOP.pdf   # Original SOP (input/reference)
├── refund.py             # Single-file refund decision CLI
├── chatbot_refund.py     # Gemini + React Ink terminal chatbot launcher/backend
├── ink_chat/             # NieR: Automata themed React Ink UI (Node)
├── refunds.json          # Runtime log of evaluated refunds (created on first refund)
├── agents.md             # This guide
└── refund_venv/          # Local Python virtual environment (not committed)
```

## Environment
- Python: 3.10+ (developed/tested with Python 3.14 in `refund_venv`)
- Dependencies: none (standard library only)
- Virtual environment: `refund_venv`

### Setup
```bash
python3 -m venv refund_venv
```

No `pip install` is required.

## How to Run

### Interactive mode (prompts staff for details)
```bash
./refund_venv/bin/python refund.py
```

### Non-interactive mode (CLI arguments)
```bash
./refund_venv/bin/python refund.py \
  --purchase-date 2026-12-17 \
  --request-date 2026-12-18 \
  --bill yes \
  --opened no \
  --amount 650 \
  --payment-method upi
```

**Arguments**
- `--purchase-date YYYY-MM-DD` — date on the bill
- `--request-date YYYY-MM-DD` — date refund is requested (defaults to today)
- `--bill yes|no` — whether the customer showed the bill
- `--opened yes|no` — whether food/drink was opened/consumed
- `--amount <number>` — refund amount in INR (e.g. `250`, `499.50`)
- `--payment-method cash|upi` — original payment method

### Built-in self-test
Runs SOP scenario checks (approve/reject/manager cases, boundary cases like 7 days and ₹500):
```bash
./refund_venv/bin/python refund.py --self-test
```

### Refund chatbot (React Ink + Gemini)
```bash
./refund_venv/bin/python chatbot_refund.py
```
- Starts with: "Tell me about the refund you need to process."
- Uses `gemini-3.5-flash-lite` by default (override with `--model` or `GEMINI_MODEL`).
- Reads `API_KEY` from `.env`, uses `Cafe refund SOP.pdf` as the source of truth (prompt + `refund.py` evaluation logic), and appends every evaluated refund to `refunds.json`.
- UI theme: NieR: Automata (charcoal/beige/crimson, YoRHa terminal styling) in `ink_chat/theme.js` + `ink_chat/cli.js`.
- Commands: `/help`, `/clear` (reset chat, keeps `refunds.json`), `/quit`; PgUp/PgDn scrolls the transcript, ↑/↓ recalls sent messages.
- Requires Node.js (dependencies in `ink_chat/node_modules`; delete `ink_chat/node_modules` and the launcher will run `npm install` again).
- Offline checks: `./refund_venv/bin/python chatbot_refund.py --self-test`.

## Output
The tool prints:
- Final decision (`Approve` / `Reject` / `Ask manager`)
- Request summary
- Per-check PASS/FAIL results (with reasons)
- Action to take
- SOP payment note

## Agent Roles (for future work)

### 1. SOP/Domain Agent
- Owns correctness of business rules.
- When SOP changes, update constants/logic in `refund.py` and the self-test cases.
- Keep decision logic traceable to SOP rule numbers.

### 2. CLI/UX Agent
- Improves prompts, error messages, and output clarity for café staff.
- Keeps the tool usable with no arguments (interactive) and scriptable (flags).
- Avoids adding dependencies unless clearly justified.

### 3. QA Agent
- Maintains/extends `--self-test` scenarios for boundary and regression cases.
- Verifies behavior for invalid inputs (bad dates, negative amounts, unknown payment method).
- Confirms exit codes and non-interactive usability.

### 4. Docs Agent
- Keeps `agents.md` aligned with actual behavior and commands.
- Documents any SOP interpretation decisions (e.g., "within 7 days" boundary).

## Conventions & Notes
- **Single-file constraint:** keep the core decision CLI in `refund.py` unless there is a strong reason to split; chatbot work lives in `chatbot_refund.py` + `ink_chat/`.
- **No external deps (refund.py):** standard library only. The chatbot backend also uses the Python standard library; its UI uses React Ink via npm in `ink_chat/`.
- **Boundary interpretation (current):** "within 7 days of purchase" is treated as `days_since_purchase <= 7` (day 7 is eligible, day 8 is not). This is encoded in the self-tests.
- **Amounts:** parsed as decimal INR values; amounts above `₹500` require manager approval (`₹500` itself does not).
- **Safety:** the tool is a decision aid; staff should follow store policy and manager guidance where applicable.

## Change Checklist
When modifying the project:
1. Read the SOP (`Cafe refund SOP.pdf`) and confirm the intended behavior.
2. Update `refund.py` logic and/or prompts.
3. Update `run_self_test()` cases to cover the change.
4. Run `./refund_venv/bin/python refund.py --self-test`.
5. Update `agents.md` if behavior or commands changed.
