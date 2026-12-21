# Agents / Project Guide

## Project
**Name:** Chai Corner Café Refund Checker  
**Source of truth:** `Cafe refund SOP.pdf` (Chai Corner Café — Standard Operating Procedure: Customer Refunds)  
**Main artifacts:** `refund.py` (deterministic CLI tool) and `chatbot_refund.py` + `ink_chat/` (streaming Gemini chatbot with React Ink terminal UI)

This project implements the café's refund SOP as a small, auditable decision tool. `refund.py` remains dependency-free and is the deterministic evaluator; the chatbot extracts structured fields with Gemini, but Python enforces product eligibility and every refund decision.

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
├── chatbot_refund.py     # Gemini streaming + React Ink terminal chatbot launcher/backend
├── ink_chat/             # NieR: Automata themed React Ink UI (Node)
│   ├── cli.js            # Chat app, layout, input handling, SSE client
│   ├── sse.js            # Incremental SSE parser
│   ├── sse.test.js       # Offline SSE parser tests
│   ├── stream_state.js   # Testable stream phase/reset/failure state machine
│   └── stream_state.test.js # Offline frontend stream-state tests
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
- Uses `gemini-3.8-flash` as primary and `gemini-3.5-flash-lite` as fallback by default (override with `--model`/`--fallback-model` or `GEMINI_PRIMARY_MODEL`/`GEMINI_MODEL`/`GEMINI_FALLBACK_MODEL`). Retry/timeout settings are centralized in `FailoverConfig`/`load_failover_config()` and configurable via `GEMINI_MAX_RETRIES`, `GEMINI_RETRY_BASE_DELAY`, `GEMINI_RETRY_MAX_DELAY`, `GEMINI_RETRY_JITTER`, and `GEMINI_REQUEST_TIMEOUT`.
- Reads `API_KEY` from `.env`, uses `Cafe refund SOP.pdf` as the source of truth (prompt + `refund.py` evaluation logic), and appends every evaluated refund to `refunds.json`.
- Streams replies end-to-end: Gemini `streamGenerateContent?alt=sse` → Python incremental SSE/JSON reply extraction → local `POST /chat/stream` SSE (`status`, `delta`, `reset`, `final`, `error`) → React Ink single assistant placeholder. Only after complete JSON with `finishReason: STOP` does the backend validate/evaluate/log the refund. `/chat` remains as the non-streaming JSON endpoint.
- **Retry/failover policy:** bounded exponential backoff with jitter on `429`/`500`/`502`/`503`/`504`, timeouts, and connection failures; never retry permanent `400`/`401`/`403`/`404`, invalid model, malformed request, malformed stream, or schema errors. After retries, switch to the fallback model. On partial-stream failure, emit `reset` (UI clears incomplete text) and stream the fallback into the same assistant message; never concatenate generations/JSON. If all models fail, show a clear error, clear incomplete output, restore the staff message to the input box, and re-enable input.
- **Deterministic product eligibility:** Gemini only extracts the product name; Python (`classify_product`) classifies it. Missing/ambiguous products ask only for product clarification; ineligible non-food/drink products get a polite refusal with no other refund questions, no verdict, and no record. Preserve the ineligible context if more details arrive, and allow an explicit product correction to make the conversation eligible again. Do not rely solely on the Gemini prompt for eligibility.
- **Resumable manager cases:** `Ask manager` is pending (`manager_review.status = "pending"`); `Approve` and `Reject` are terminal. Pending cases are loaded from `refunds.json` at startup/reset and resumed by explicit staff reports without a new ID/record. Approval/denial update the existing record in place (preserving ID, original details, `customer_reason`) and record timestamps/details. Customer reasons, speculation, questions, hearsay, and LLM-invented approval never count as manager approval. Manager approval satisfies only the manager-approval rule and cannot bypass failed SOP rules 1–3. Repeated terminal updates and failed/interrupted SSE responses never re-process, duplicate, or finalize pending cases.
- UI theme: NieR: Automata (charcoal/beige/crimson, YoRHa terminal styling) in `ink_chat/theme.js` + `ink_chat/cli.js`. The status line distinguishes generating, retrying, switching models, complete, and failed states.
- Commands: `/help`, `/clear` (reset chat, keeps `refunds.json`), `/quit`; PgUp/PgDn scrolls the transcript, ↑/↓ recalls sent messages.
- Requires Node.js (dependencies in `ink_chat/node_modules`; delete `ink_chat/node_modules` and the launcher will run `npm install` again).
- Offline checks: `./refund_venv/bin/python chatbot_refund.py --self-test`, `./refund_venv/bin/python refund.py --self-test`, and `node --test ink_chat/sse.test.js ink_chat/stream_state.test.js`.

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

## Streaming Architecture
- **Backend (`chatbot_refund.py`):** `SSEParser` incrementally parses Gemini SSE bytes (including split UTF-8/CRLF), `ReplyStreamExtractor` emits only the top-level JSON `reply` string while buffering split escapes/surrogates, and `stream_gemini()` performs one SSE attempt, consumes all text parts, requires `finishReason: STOP`, and classifies errors (`retryable`, `kind`, `status`, `retry_after`). `ChatService.chat_stream()` holds the lock, yields `status` (`generating`/`retrying`/`switching`), `delta`, and explicit `reset` events while orchestrating bounded retries and failover; it validates/evaluates/logs only after complete JSON and yields `final`. `try/finally` closes the Gemini generator and releases the lock. `BackendHandler` serves `POST /chat/stream` with SSE events `status`, `delta`, `reset`, `final`, and `error`; client disconnects close the generator. `/chat` consumes the same stream internally and returns final JSON.
- **Frontend (`ink_chat/cli.js`, `ink_chat/sse.js`, `ink_chat/stream_state.js`):** decodes streaming bytes with `TextDecoder`, parses SSE incrementally, applies each event to the pure stream-state machine, updates one assistant placeholder per delta, clears it on `reset`, and reconciles it with the final event. The status line shows generating/retrying/switching/complete/failed phases. On complete failure, the placeholder is removed (incomplete output is never presented as success), a clear system error is shown, and the original user message is restored to the input box. The NieR theme/layout is unchanged.

## Conventions & Notes
- **Single-file constraint:** keep the core decision CLI in `refund.py` unless there is a strong reason to split; chatbot work lives in `chatbot_refund.py` + `ink_chat/`. Do not rely solely on the Gemini prompt for product eligibility or manager approval; keep those checks deterministic in Python.
- **No external deps (refund.py):** standard library only. The chatbot backend also uses the Python standard library; its UI uses React Ink via npm in `ink_chat/`.
- **Streaming safety:** never evaluate partial JSON, never concatenate generations, emit `reset` before fallback output after a partial failure, never retry permanent/schema errors, and keep the SSE parser/extractor chunk-boundary safe. Failed/interrupted streams must never finalize pending manager cases or write refund records. Add offline tests in `run_self_test()`, `ink_chat/sse.test.js`, and `ink_chat/stream_state.test.js` when changing this path.
- **Manager case integrity:** pending and terminal duplicate tracking are separate; terminal cases stay protected. `RefundStore.update()` updates records atomically in place preserving `id`/`created_at`, original details, and `customer_reason`.
- **Boundary interpretation (current):** "within 7 days of purchase" is treated as `days_since_purchase <= 7` (day 7 is eligible, day 8 is not). This is encoded in the self-tests.
- **Amounts:** parsed as decimal INR values; amounts above `₹500` require manager approval (`₹500` itself does not).
- **Safety:** the tool is a decision aid; staff should follow store policy and manager guidance where applicable.

## Change Checklist
When modifying the project:
1. Read the SOP (`Cafe refund SOP.pdf`) and confirm the intended behavior.
2. Update `refund.py` logic and/or prompts; keep `refund.py` deterministic and unchanged unless SOP logic changes.
3. Update `run_self_test()` cases (and Node tests for frontend behavior) to cover the change.
4. Run `./refund_venv/bin/python refund.py --self-test`, `./refund_venv/bin/python chatbot_refund.py --self-test`, and `node --test ink_chat/sse.test.js ink_chat/stream_state.test.js`.
5. Update `README.md`/`agents.md` if behavior or commands changed.
