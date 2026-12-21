# Chai Corner Café — Refund Checker & Chatbot

A small, auditable implementation of **Chai Corner Café's Standard Operating Procedure: Customer Refunds**, with two ways to use it:

- **`refund.py`** — the original deterministic CLI for checking a refund request against the SOP.
- **`chatbot_refund.py` + `ink_chat/`** — a conversational terminal chatbot with a **NieR: Automata** themed **React Ink** UI, powered by the **Gemini API**, and backed by the same SOP rules.

Evaluated chatbot refunds are appended to **`refunds.json`**.

---

## Features

- **SOP-driven decisions**: `Cafe refund SOP.pdf` is read at runtime and used as the source of truth.
- **Deterministic evaluation**: once the chatbot collects the request details, the final verdict is computed by `refund.py`'s logic, not guessed by the model.
- **Gemini structured extraction**: natural-language requests are converted into refund fields (dates, bill shown, opened/consumed, amount, payment method) via JSON schema output.
- **Persistent audit log**: every new evaluated refund is saved to `refunds.json` with its checks, reasons, action, and metadata.
- **NieR: Automata terminal theme**: charcoal/beige/crimson palette, YoRHa terminal header, framed verdict cards, custom spinner, and glyphs.
- **No Python dependencies**: the backend uses only the Python standard library. The frontend uses React + Ink via npm.
- **Self-tests**: offline checks for SOP loading, extraction/validation, evaluation, and JSON storage.

---

## Repository Structure

```text
refund-checker/
├── Cafe refund SOP.pdf   # Source of truth (not committed; see Setup)
├── refund.py             # Original deterministic refund decision CLI
├── chatbot_refund.py     # Chatbot launcher + local Python backend
├── ink_chat/             # React Ink terminal UI (Node)
│   ├── cli.js            # Chat app, layout, input handling, rendering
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

   Optional model override:

   ```env
   GEMINI_MODEL=gemini-3.5-flash-lite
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

#### Model selection

The default model is **`gemini-3.5-flash-lite`** (fast, structured-output friendly). Override it per run:

```bash
./refund_venv/bin/python chatbot_refund.py --model gemini-flash-lite-latest
```

or set `GEMINI_MODEL` in `.env`. Any Gemini model that supports `generateContent` with structured JSON output can be used.

> Free-tier rate limits and latency vary by model and account. If a model returns 429/503, the backend retries automatically with backoff; `gemini-3.5-flash-lite` is recommended for snappy interactive use.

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

#### Offline self-test

```bash
./refund_venv/bin/python chatbot_refund.py --self-test
```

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

1. `chatbot_refund.py` loads `.env`, extracts text from `Cafe refund SOP.pdf`, and starts a local backend bound to `127.0.0.1` on an ephemeral port with a per-run auth token.
2. It launches the React Ink UI (`ink_chat/cli.js`) and passes the backend URL/token via environment variables.
3. The Ink UI sends chat messages to the local backend. The backend calls Gemini with:
   - the SOP text as the system instruction,
   - the conversation history,
   - a JSON response schema for `{ reply, action, refund }`.
4. Gemini returns a conversational reply and extracted refund fields. The backend validates dates, booleans, amount, and payment method using `refund.py` parsers.
5. When all fields are present, the backend calls `refund.py`'s `evaluate_refund()` for the final **Approve / Reject / Ask manager** decision and appends the record to `refunds.json`.
6. If details are missing or invalid, the backend asks follow-up questions instead of evaluating. Duplicate submissions of the same request in one session are not logged twice.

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
      "model": "gemini-3.5-flash-lite"
    }
  ],
  "updated_at": "2026-12-21T13:28:56+05:30"
}
```

---

## Notes

- `.env`, `Cafe refund SOP.pdf`, `refunds.json`, `ink_chat/node_modules/`, and `refund_venv/` are intentionally gitignored.
- The chatbot is a decision aid; staff should follow store policy and manager guidance where applicable.
- For debugging backend/Gemini issues, run with `CHATBOT_DEBUG=1`; details are written to `/tmp/opencode/refund_chatbot_debug.log`.
