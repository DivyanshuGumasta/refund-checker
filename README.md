# Chai Corner Café — Refund Checker & Chatbot

A small, auditable implementation of **Chai Corner Café's Standard Operating Procedure: Customer Refunds**, with two ways to use it:

- **`refund.py`** — the original deterministic CLI for checking a refund request against the SOP.
- **`chatbot_refund.py` + `ink_chat/`** — a conversational terminal chatbot with a **NieR: Automata** themed **React Ink** UI, powered by the **Gemini API**, and backed by the same SOP rules.

Evaluated chatbot refunds are appended to **`refunds.json`**.

---

## Features

- **SOP-driven decisions**: `Cafe refund SOP.pdf` is read at runtime and used as the source of truth.
- **Deterministic evaluation**: once the chatbot collects the request details, the final verdict is computed by `refund.py`'s logic, not guessed by the model.
- **Deterministic product eligibility**: Gemini extracts the product name, but Python classifies it against the café's food/drink scope before any other refund questions or evaluation. Missing or ambiguous products get a clarification question only; ineligible products get a polite refusal with no refund questions, verdict, or record. An explicit product correction makes the conversation eligible again.
- **Automatic retries and model failover**: Gemini streaming calls retry transient failures with bounded exponential backoff and jitter, then fail over from `gemini-3.8-flash` to `gemini-3.5-flash-lite`. Permanent errors and malformed/schema-invalid responses are not retried.
- **Gemini structured extraction**: natural-language requests are converted into refund fields (product, customer reason, dates, bill shown, opened/consumed, amount, payment method) via JSON schema output.
- **Streaming replies**: Gemini's SSE stream is parsed incrementally by the Python backend and forwarded to the Ink UI over `POST /chat/stream` (`status`, `delta`, `reset`, `final`, `error` events), so reply text appears as it is generated while evaluation still waits for the complete response. A failed partial generation is explicitly reset before fallback output streams into the same assistant message; generations are never concatenated.
- **Resumable manager cases**: `Ask manager` is a pending state. Staff can report `Approve` or `Reject` later (even after a restart) and the existing record is updated in place with the same ID, original details, customer reason, approval/denial timestamp, and details. Approval satisfies only the manager-approval rule and cannot override failed SOP rules 1–3. Repeated or failed updates never create duplicate records or finalize a pending case.
- **Persistent audit log**: every new evaluated refund is saved to `refunds.json` with its checks, reasons, action, and metadata.
- **NieR: Automata terminal theme**: charcoal/beige/crimson palette, YoRHa terminal header, framed verdict cards, custom spinner, and glyphs.
- **No Python dependencies**: the backend uses only the Python standard library. The frontend uses React + Ink via npm.
- **Self-tests**: offline checks for SOP loading, extraction/validation, product eligibility, failover/retries, streaming resets, manager pending/approval/denial cases, storage integrity, and the SSE/frontend state machine.

---

## Repository Structure

```text
refund-checker/
├── Cafe refund SOP.pdf   # Source of truth (not committed; see Setup)
├── refund.py             # Original deterministic refund decision CLI
├── chatbot_refund.py     # Chatbot launcher + local Python backend
├── ink_chat/             # React Ink terminal UI (Node)
│   ├── cli.js            # Chat app, layout, input handling, rendering
│   ├── sse.js            # Incremental SSE parser for streaming replies
│   ├── sse.test.js       # Offline SSE parser tests (node --test)
│   ├── stream_state.js   # Testable stream phase/reset/failure state machine
│   ├── stream_state.test.js # Offline frontend stream-state tests
│   ├── theme.js          # NieR: Automata palette and glyphs
│   ├── package.json
│   └── package-lock.json
├── refunds.json          # Runtime log of evaluated refunds (created on first refund)
├── agents.md             # Project guide and conventions
├── run_example.txt       # Example non-interactive refund.py invocation
├── README.md
└── refund_venv/          # Local Python virtual environment (not committed)
```

---

## SOP Rules Implemented

1. A refund is allowed only within **7 days** of purchase.
2. The customer must **show the bill**.
3. Food or drink that has been **opened** gets no refund.
4. Refunds **above ₹500** need **manager approval**.

**Decision logic**
- If any of rules 1–3 fails → **Reject**
- If rules 1–3 pass and the amount is above ₹500 → **Ask manager**
- Otherwise → **Approve**

Refunds are paid back the same way the customer paid (cash or UPI).

Boundary interpretation: day 7 is eligible (`days_since_purchase <= 7`), and exactly ₹500 does not require manager approval.

---

## Requirements

- **Python 3.10+**
- **Node.js 20+ and npm** (for the React Ink UI)
- A **Gemini API key** from Google AI Studio
- `pdftotext` (from `poppler-utils`) recommended for reading the SOP PDF; if unavailable, the chatbot falls back to an embedded copy of the same SOP.

---

## Setup

1. **Create the Python virtual environment** (already present locally, not committed):

   ```bash
   python3 -m venv refund_venv
   ```

2. **Add your API key** in `.env` in the project root (ignored by git):

   ```env
   API_KEY=your_gemini_api_key
   ```

   Optional model/failover overrides:

   ```env
   GEMINI_PRIMARY_MODEL=gemini-3.8-flash
   GEMINI_FALLBACK_MODEL=gemini-3.5-flash-lite
   # Set GEMINI_FALLBACK_MODEL= to disable failover.
   # GEMINI_MODEL is also accepted as an alias for the primary model.

   # Optional retry/timeout tuning:
   GEMINI_MAX_RETRIES=1
   GEMINI_RETRY_BASE_DELAY=1.0
   GEMINI_RETRY_MAX_DELAY=8.0
   GEMINI_RETRY_JITTER=0.25
   GEMINI_REQUEST_TIMEOUT=120
   ```

3. **Place the SOP PDF** at `Cafe refund SOP.pdf` in the project root (ignored by git). The chatbot reads it as the source of truth.

4. **Install Ink frontend dependencies**:

   ```bash
   cd ink_chat && npm install && cd ..
   ```

   The launcher also runs `npm install` automatically if `ink_chat/node_modules` is missing.

---

## How to Run

### Chatbot (React Ink + Gemini)

```bash
./refund_venv/bin/python chatbot_refund.py
```

The app opens with:

> **Tell me about the refund you need to process.**

Then describe a refund in plain language, for example:

> Customer bought a coffee on 2026-12-18 for ₹250 cash, showed the bill, and it wasn't opened.

The assistant collects missing details, validates them, evaluates the request against the SOP, shows a verdict card, and logs the result in `refunds.json`.

#### Model selection, retries, and failover

The default primary model is **`gemini-3.8-flash`** and the default fallback is **`gemini-3.5-flash-lite`**. Override them per run:

```bash
./refund_venv/bin/python chatbot_refund.py \
  --model gemini-3.8-flash \
  --fallback-model gemini-3.5-flash-lite
```

or set `GEMINI_PRIMARY_MODEL` / `GEMINI_MODEL` and `GEMINI_FALLBACK_MODEL` in `.env`. Any Gemini model that supports `streamGenerateContent` (SSE) with structured JSON output can be used.

The backend retries transient failures (`429`, `500`, `502`, `503`, `504`, timeouts, connection failures) with bounded exponential backoff and jitter (honouring a sane `Retry-After` up to `GEMINI_RETRY_MAX_DELAY`), then switches to the fallback model. Permanent failures (`400`, `401`, `403`, `404`, invalid model, malformed request, malformed stream, or unreadable model JSON) abort immediately without retrying or failing over.

If a stream fails after partial reply text was shown, the backend sends an explicit `reset` event, the UI clears the incomplete text, and the fallback streams into the same assistant message — generations are never concatenated. If every configured model fails, the UI shows a clear error, removes incomplete output, restores the staff message to the input box, and returns the terminal to a ready state. The status line distinguishes generating, retrying, switching models, complete, and failed states.

> Free-tier rate limits and latency vary by model and account. Retries and failover keep the app usable during transient 503s/timeouts, but if all configured models are unavailable the request fails cleanly with the message restored.

#### Chatbot commands and keys

| Input | Action |
|---|---|
| `/help` | Show usage help |
| `/clear` | Reset the conversation (keeps `refunds.json`) |
| `/quit` | Exit the chatbot |
| `Enter` | Send message |
| `↑` / `↓` | Recall previously sent messages |
| `PgUp` / `PgDn` | Scroll the transcript |
| `←` / `→`, `Home` / `End` | Move cursor in input |
| `Backspace` / `Delete` | Delete before cursor |
| `Esc` | Clear current input |
| `Ctrl+C` | Exit |

#### Offline self-tests

```bash
./refund_venv/bin/python chatbot_refund.py --self-test
node --test ink_chat/sse.test.js ink_chat/stream_state.test.js
```

The Python self-test uses fake Gemini streams and covers incremental reply extraction, split JSON escapes, SSE chunk boundaries, truncated/blocked/malformed streams, retry classification, bounded retry and failover, reset behavior on partial failures, product eligibility/context/correction, manager pending/approval/denial/resumability, refund storage integrity, duplicate protection, and the local HTTP endpoints. No live API key is required. The Node tests cover SSE chunk boundaries and the frontend stream-state machine (status phases, reset clearing, and failure input restoration).

### Original refund CLI

Interactive mode:

```bash
./refund_venv/bin/python refund.py
```

Non-interactive mode:

```bash
./refund_venv/bin/python refund.py \
  --purchase-date 2026-12-17 \
  --request-date 2026-12-18 \
  --bill yes \
  --opened no \
  --amount 650 \
  --payment-method upi
```

CLI self-test:

```bash
./refund_venv/bin/python refund.py --self-test
```

---

## How the Chatbot Works

1. `chatbot_refund.py` loads `.env`, extracts text from `Cafe refund SOP.pdf`, reads the failover/retry configuration, and starts a local backend bound to `127.0.0.1` on an ephemeral port with a per-run auth token.
2. It launches the React Ink UI (`ink_chat/cli.js`) and passes the backend URL/token, primary/fallback model labels, and SOP/log labels via environment variables.
3. The Ink UI sends chat messages to `POST /chat/stream`. The backend calls Gemini's streaming REST endpoint (`streamGenerateContent?alt=sse`) with:
   - the SOP text as the system instruction,
   - the conversation history plus pending manager-case summaries,
   - a JSON response schema for `{ reply, action, refund, manager }`.
4. The backend parses Gemini's SSE events incrementally and extracts only the top-level JSON `reply` string, correctly handling escapes and multi-byte UTF-8 split across network chunks. It forwards reply text to the UI as SSE `delta` events, status changes as `status` events (`generating`, `retrying`, `switching`), explicit clears as `reset` events, and the authoritative result as a `final` event. Structured fields, braces, and partial JSON are never sent as reply text.
5. Only after Gemini finishes with `finishReason: STOP` and the complete JSON parses does the backend run validation and business logic:
   - Product eligibility is classified deterministically in Python (not left to the prompt). Missing/ambiguous products trigger only a product-clarification question; ineligible non-food/non-drink products get a polite refusal with no other refund questions, no verdict, and no record. The ineligible context is preserved if staff supplies more details, and an explicit product correction makes the conversation eligible again.
   - When all request fields are present, `refund.py`'s `evaluate_refund()` computes the verdict and a new record is appended to `refunds.json` (duplicate pending/terminal requests are recognized by signature and not logged twice).
   - For `Ask manager` cases, the record stays pending with `manager_review.status = "pending"`. Later staff reports of an explicit, non-speculative manager approval or denial update the same record in place: the ID, original details, and customer reason are preserved; approval/denial timestamps and details are recorded. Customer claims, questions, speculation, and LLM-invented approval never count. Manager approval satisfies only rule 4 and cannot override failed SOP rules 1–3. Repeated terminal updates and interrupted/failed streams never finalize or duplicate a case.
6. Retryable Gemini failures (`429`/`500`/`502`/`503`/`504`, timeouts, connection failures) are retried with bounded exponential backoff and jitter on the primary model, then the fallback model. Permanent errors and malformed/schema-invalid responses abort immediately. If a failure happens after partial text was emitted, the backend sends `reset`, the UI clears the incomplete text, and the fallback generation streams into the same assistant message without concatenation. If every model fails, the backend sends `error`; the UI shows a clear failure, clears incomplete output, restores the staff message to the input box, and re-enables input. No refund is evaluated, logged, or added to conversation history on a failed stream, and the service lock is always released on errors or client disconnects.
7. If details are missing or invalid, the backend asks follow-up questions instead of evaluating.
8. Pending manager cases are reloaded from `refunds.json` at backend startup and after `/reset`, so an `Ask manager` case can be resumed later (including after restarting the app) without creating a second ID or record. Pending cases are only transitioned to terminal by a completed, validated stream.
9. `POST /chat` remains available as a non-streaming JSON endpoint that returns the same final payload by consuming the streaming service internally.

---

## `refunds.json` Format

Each evaluated refund is stored as an entry in a `refunds` array:

```json
{
  "refunds": [
    {
      "id": "RF-20261221-F4A534",
      "created_at": "2026-12-21T13:28:56+05:30",
      "purchase_date": "2026-12-18",
      "request_date": "2026-12-21",
      "days_since_purchase": 3,
      "bill_shown": true,
      "opened": false,
      "amount": 250,
      "currency": "INR",
      "payment_method": "cash",
      "product": "masala chai",
      "customer_reason": "Too salty",
      "decision": "Approve",
      "reasons": ["All SOP checks passed."],
      "checks": [
        {
          "passed": true,
          "message": "Within 7-day refund window (3 day(s) since purchase)."
        }
      ],
      "action": "Issue refund of ₹250 via cash.",
      "payment_note": "Refunds are paid back the same way the customer paid (cash or UPI).",
      "sop_source": "Cafe refund SOP.pdf",
      "model": "gemini-3.8-flash"
    }
  ],
  "updated_at": "2026-12-21T13:28:56+05:30"
}
```

Records created by earlier versions (without `product`, `customer_reason`, or `manager_review`) remain readable and compatible. `Ask manager` records include a `manager_review` object that tracks the pending state and later decision, for example:

```json
"manager_review": {
  "status": "pending",
  "requested_at": "2026-12-21T13:30:00+05:30",
  "updated_at": "2026-12-21T13:30:00+05:30",
  "decided_at": null,
  "details": null,
  "requested_info": null,
  "notes": []
}
```

When staff report an explicit manager approval or denial, the same record (same `id`, original details, and `customer_reason`) is updated in place: `decision` becomes `Approve` or `Reject`, `manager_review.status` becomes `approved` or `denied`, and `approved_at`/`denied_at`, `decided_at`, `details`, and `evidence` are recorded. If a stored pending case actually fails SOP rules 1–3, manager approval cannot override them: the decision becomes `Reject` and `manager_review.sop_override_blocked` is set to `true`.

---

## Notes

- `.env`, `Cafe refund SOP.pdf`, `refunds.json`, `ink_chat/node_modules/`, and `refund_venv/` are intentionally gitignored.
- The chatbot is a decision aid; staff should follow store policy and manager guidance where applicable.
- For debugging backend/Gemini issues, run with `CHATBOT_DEBUG=1`; details are written to `/tmp/opencode/refund_chatbot_debug.log`.
