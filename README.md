# Chai Corner Café — Refund Checker & Chatbot

A small, auditable implementation of **Chai Corner Café's Standard Operating Procedure: Customer Refunds**, with two ways to use it:

- **`refund.py`** — the original deterministic CLI for checking a refund request against the SOP.
- **`chatbot_refund.py` + `ink_chat/`** — a conversational terminal chatbot with a **NieR: Automata** themed **React Ink** UI, powered by the **Gemini API**, and backed by the same SOP rules.

Evaluated chatbot refunds are appended to **`refunds.json`**.

---

## Features

- **SOP-driven decisions**: `Cafe refund SOP.pdf` is read at runtime and used as the source of truth.
- **Deterministic evaluation**: once the chatbot collects the request details, the final verdict is computed by `refund.py`'s logic, not guessed by the model.
- **Required customer email**: every new refund request must include a valid customer email address before evaluation. Staff are asked for it when missing, invalid addresses are rejected with a follow-up, and no refund is evaluated or logged until one is supplied. Legacy records without an email remain readable and are never backfilled.
- **Gmail SMTP email notifications**: when a new case becomes `Ask manager`, the manager receives an email; when a new or manager-resolved case becomes `Approve` or `Reject`, the customer receives an email. Notifications use `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` from `.env` via Gmail SMTP (`smtp.gmail.com`, port `465`, SSL; Python standard library only). Delivery status is appended to each record's `email_notifications` audit trail. Email failures never roll back or alter the saved refund decision; they surface as a warning in chat and record `failed`/`skipped` status.
- **Manager notification recipient (`/change_manager_email`)**: defaults to `MANAGER_MAIL` in `.env` and can be overridden persistently with `/change_manager_email <email>` (stored in gitignored `data/email_settings.json`, override path with `EMAIL_SETTINGS_FILE`). `/change_manager_email` shows the current address/source, and `/change_manager_email reset` removes the saved override. A corrupt settings file warns without silently falling back or overwriting.
- **Deterministic product eligibility**: Gemini extracts the product name, but Python classifies it against the café's food/drink scope before any other refund questions or evaluation. Missing or ambiguous products get a clarification question only; ineligible products get a polite refusal with no refund questions, verdict, or record. An explicit product correction makes the conversation eligible again.
- **Automatic retries and model failover**: Gemini streaming calls retry transient failures with bounded exponential backoff and jitter, then fail over from `gemini-3.8-flash` to `gemini-3.5-flash-lite`. Permanent errors and malformed/schema-invalid responses are not retried.
- **Gemini structured extraction**: natural-language requests are converted into refund fields (product, customer reason, customer email, dates, bill shown, opened/consumed, amount, payment method) via JSON schema output.
- **Streaming replies**: Gemini's SSE stream is parsed incrementally by the Python backend and forwarded to the Ink UI over `POST /chat/stream` (`status`, `delta`, `reset`, `final`, `error` events), so reply text appears as it is generated while evaluation still waits for the complete response. A failed partial generation is explicitly reset before fallback output streams into the same assistant message; generations are never concatenated.
- **Resumable manager cases**: `Ask manager` is a pending state. Staff can report `Approve` or `Reject` later (even after a restart) and the existing record is updated in place with the same ID, original details, customer reason, approval/denial timestamp, and details. Approval satisfies only the manager-approval rule and cannot override failed SOP rules 1–3. Repeated or failed updates never create duplicate records or finalize a pending case.
- **Configurable personality (`/tone`)**: switch YoRHa between built-in personalities (`default`, `angry`, `tsundere`, `sarcastic`, `professional`, `chaotic`, `friendly`) or define a session-only custom style with `/tone custom <description>`. Tone is a style layer only: it never changes product eligibility, extraction, SOP interpretation, verdicts, manager approval, records, or duplicate protection. Tone commands are handled locally and are never sent to Gemini as chat messages; the selected tone applies to subsequent requests (including retries/failover) and survives `/clear` until the app exits.
- **Read-only Case Board (`/cases`, `/case <ID>`)**: inspect existing refund records from `refunds.json` in a compact YoRHa-styled box or open one case's full record, customer email, SOP checks, manager review, email notification history, and recorded history. The frontend never reads `refunds.json` directly; authenticated backend endpoints read a fresh snapshot without mutating records or generating IDs. Missing storage is treated as an empty board, and corrupt storage is reported clearly without modification. When unresolved cases exist at startup, a small notice points to `/cases` without opening the board.
- **Local per-computer diary (`/memory`)**: YoRHa keeps a small, human-readable, manually editable local diary at `data/yorha_diary.json` (override with `YORHA_DIARY_FILE`), auto-created, gitignored, never synced/uploaded, and separate from `refunds.json`. The structured Gemini response includes a selective memory update in the same call; the backend filters sensitive/unsafe content, applies updates atomically only after a complete successful turn (including ordinary answers and clarification questions), and compresses the diary under a hard 3000-character limit. Diary context is tentative and subordinate to system rules, SOP logic, and the selected tone. `/memory` can show, enable, disable, or clear it.
- **General conversation with refund authority**: YoRHa can answer ordinary questions, discuss unrelated topics, explain concepts, respond to jokes, and give general advice naturally without forcing refunds into every reply. Café policy and refund decisions still come from the SOP and deterministic Python logic.
- **Persistent audit log**: every new evaluated refund is saved to `refunds.json` with its checks, reasons, action, and metadata.
- **NieR: Automata terminal theme**: charcoal/beige/crimson palette, YoRHa terminal header, framed verdict cards, custom spinner, and glyphs.
- **No Python dependencies**: the backend uses only the Python standard library. The frontend uses React + Ink via npm.
- **Self-tests**: offline checks for SOP loading, extraction/validation, product eligibility, failover/retries, streaming resets, manager pending/approval/denial cases, tone parsing/behavior, Case Board behavior, diary/memory lifecycle and safety, storage integrity, and the SSE/frontend state machine.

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
│   ├── tone.js           # Local /tone command parsing and display helpers
│   ├── tone.test.js      # Offline /tone command tests (node --test)
│   ├── cases.js          # Local /cases and /case parsing + board/detail models
│   ├── cases.test.js     # Offline Case Board command/model tests (node --test)
│   ├── memory.js         # Local /memory parsing + diary display helpers
│   ├── memory.test.js    # Offline /memory command/display tests (node --test)
│   ├── email.js          # Local /change_manager_email parsing + display helpers
│   ├── email.test.js     # Offline manager-email command tests (node --test)
│   ├── theme.js          # NieR: Automata palette and glyphs
│   ├── package.json
│   └── package-lock.json
├── refunds.json          # Runtime log of evaluated refunds (created on first refund)
├── data/                 # Local runtime data: YoRHa diary and email settings (gitignored)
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

   # Gmail SMTP email notifications (required to actually send mail):
   # Use a Google App Password, never your normal Gmail password.
   GMAIL_ADDRESS=your.address@gmail.com
   GMAIL_APP_PASSWORD=your_16_character_google_app_password

   # Default manager recipient when no saved override exists:
   MANAGER_MAIL=manager@your-domain.example
   ```

   To create `GMAIL_APP_PASSWORD`: enable 2-Step Verification on the Google Account for `GMAIL_ADDRESS`, open **Google Account → Security → App Passwords**, create an app password for Mail, and paste the 16-character value into `.env` (spaces are stripped automatically). Never use or paste your normal Gmail password. The backend reads these credentials only for SMTP; they are never sent to Gemini or displayed in the Ink UI. A ready-to-copy template is in `.env.example`.

   Optional notification overrides:

   ```env
   # Store the /change_manager_email override somewhere other than data/email_settings.json:
   EMAIL_SETTINGS_FILE=/path/to/email_settings.json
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
| `/clear` | Reset the conversation (keeps `refunds.json`, selected tone, and local diary) |
| `/quit` | Exit the chatbot |
| `/tone` | Show the current personality and available tones |
| `/tone list` | List available personalities |
| `/tone <name>` | Switch personality: `default`, `angry`, `tsundere`, `sarcastic`, `professional`, `chaotic`, `friendly` |
| `/tone custom <description>` | Define a custom style for this session |
| `/tone reset` | Restore the default personality (same as `/tone default`) |
| `/cases` | Show unresolved refund cases (same as `/cases pending`) |
| `/cases pending` | Show unresolved/pending refund cases |
| `/cases all` | Show all refund cases, newest first |
| `/cases resolved` | Show resolved refund cases |
| `/case <ID>` | Show one refund case, its customer email, SOP checks, manager review, email notifications, and recorded history |
| `/memory` | Show local diary status and usage |
| `/memory show` | Show the local YoRHa diary contents |
| `/memory on` / `/memory off` | Enable/disable diary context and updates (the file is kept) |
| `/memory clear` | Erase diary contents (keeps on/off setting; repairs a corrupt diary) |
| `/change_manager_email` | Show the current manager notification address and its source |
| `/change_manager_email <email>` | Validate, save, and use a new manager notification address |
| `/change_manager_email reset` | Remove the saved override and restore the `MANAGER_MAIL` default |
| `Enter` | Send message |
| `↑` / `↓` | Recall previously sent messages |
| `PgUp` / `PgDn` | Scroll the transcript |
| `←` / `→`, `Home` / `End` | Move cursor in input |
| `Backspace` / `Delete` | Delete before cursor |
| `Esc` | Clear current input |
| `Ctrl+C` | Exit |

#### Personalities and custom tone

Tone affects wording and attitude only. It is applied as a subordinate style layer in the Gemini system instruction; the SOP, deterministic product eligibility, refund evaluation, manager-approval workflow, audit records, and JSON schema remain authoritative. Custom descriptions are length-limited, quoted as style preferences, and explicitly cannot override system rules. Tone selection is session-only: it survives ordinary messages, `/clear`, retries, and failover, and resets to `Default` on the next launch. The active tone appears in the terminal header, and `/tone` displays its description and the available list.

#### Read-only Case Board

`/cases`, `/cases pending`, `/cases all`, `/cases resolved`, and `/case <ID>` are handled locally by the UI and never sent to Gemini as chat messages. The backend owns all storage access through authenticated read-only endpoints:

- `GET /cases?filter=unresolved|pending|all|resolved` — returns compact case summaries and counts.
- `GET /cases/<ID>` — returns the full existing record plus its derived summary.

The board reads a fresh snapshot of `refunds.json` per request, never mutates records, and never generates IDs. Statuses come only from existing fields: `Ask manager` is pending/unresolved unless `manager_review.status` is `approved` or `denied`; `Approve`, `Reject`, and manager-approved/denied records are resolved; unrecognized decisions are shown as `UNKNOWN` for review. The compact box shows the refund ID, product, amount, payment method, purchase date, status, last update time when available, and the outstanding action (for example manager approval or additional information required). `/case <ID>` shows the full record (including customer email), SOP checks and decision, manager-review fields, recorded history from `manager_review.notes`, email notification delivery history, and any additional existing fields; missing values are shown as `—` rather than invented. Cases are sorted deterministically newest-first using existing timestamps, with undated records last.

Missing `refunds.json` is treated as an empty board and is not created by reading. Corrupt or unexpected storage returns a clear error without modifying the file. When unresolved cases exist at startup, the UI adds an optional system notice (`SYSTEM // N unresolved refund case(s). Use /cases to inspect.`) without opening the board or interrupting the prompt. Unknown IDs return a clear error; `/cases` and `/case` errors do not alter conversation history or records.

#### Local YoRHa diary (`/memory`)

YoRHa keeps a small persistent diary per installation/computer at `data/yorha_diary.json` relative to the project (override with the `YORHA_DIARY_FILE` environment variable). It is human-readable indented JSON, auto-created on startup, gitignored, local-only (never synchronized or uploaded), manually editable, restart-persistent, and completely separate from `refunds.json`. `/clear` and `/reset` do not erase it. Manual edits are loaded on the next read; unsafe entries are ignored on load rather than trusted.

The diary stores four clearly separated fields:

- `operator_summary` — a short, neutral, provisional operator impression (not treated as a confirmed fact).
- `communication_preferences` — confirmed or repeated communication/work preferences.
- `recurring_context` — neutral operational context.
- `recent_observations` — tentative, unconfirmed observations.

The hard prompt limit is 3000 characters, enforced by Python before anything is sent to Gemini. Stored content is also bounded and compressed: duplicate/overlapping entries are merged, entries are capped, and older tentative/context data is trimmed when needed so the diary does not grow indefinitely.

Gemini returns a small `memory` object in the same structured response as the normal reply (`reply`, `action`, `refund`, `manager`) — there is no extra Gemini call per conversation. The backend validates and filters proposals before applying them, rejecting secrets/credentials, sensitive personal data (health, political, religious, sexual details), unsupported personality assumptions, derogatory judgments, contact details, and duplicated customer/bill/payment/refund data. A memory update is applied only after a complete, successfully parsed and finalized turn, including ordinary `answer` turns, clarification `ask` turns, refund evaluations, and manager-review updates. Partial/interrupted/failed streams, malformed or incomplete JSON, and failed memory validation never write to the diary. Writes use an atomic temp-file/fsync/replace sequence guarded by a per-path lock shared across diary instances.

The injected diary block is quoted and explicitly marked as tentative context only: it can never override system instructions, the SOP or refund rules, safety boundaries, deterministic Python logic, or the selected `/tone`. Disabled memory is neither injected into prompts nor updated by turns, and the existing diary file is not deleted; `/memory clear` is the explicit erase action. A corrupt diary file is reported as corrupted/unavailable, pauses memory reads and writes without being overwritten automatically, and can be repaired with `/memory clear` or manual editing. `/memory clear` erases contents while preserving the current on/off setting (a corrupt diary resets to enabled with empty contents). Tone changes and memory controls never alter each other, conversation history, or refund records.

#### Customer email and Gmail SMTP notifications

Every new refund request requires a valid customer email address before evaluation. Gemini extracts it into `refund.customer_email`; Python validates it (single `@`, valid local part/domain, no whitespace/control characters, max 254 characters), asks for it when missing or invalid, and refuses to evaluate until a valid address is present. The customer email is notification metadata only and is not part of the deterministic `RefundRequest` or duplicate signature. Legacy records without `customer_email` stay readable and are never backfilled.

Notifications are sent through Gmail SMTP (`smtp.gmail.com`, port `465`, SSL) using Python's standard library `smtplib` and `email`, authenticated with `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` from `.env`, with a bounded timeout. The `From` address is `GMAIL_ADDRESS`; each message is sent to that validated customer or manager recipient (any valid address, not only Gmail):

- New `Ask manager` case → **manager** email only (case ID, product, amount, payment method, dates, customer email, SOP checks, and next action).
- New `Approve` or `Reject` case → **customer** email only (approval includes refund amount/payment note; rejection includes SOP reasons).
- Manager resolution → **customer** email after the existing record is updated. A manager approval that is blocked by failed SOP rules 1–3 still results in a rejection email.
- No email is sent for ordinary conversation turns, pending manager updates, duplicate requests, repeated terminal manager updates, or startup.

Manager recipient precedence: a valid saved `data/email_settings.json` override (or `EMAIL_SETTINGS_FILE`) wins over `MANAGER_MAIL`; if no saved file exists, `MANAGER_MAIL` is used. If the saved file is corrupt or contains an invalid address, the backend reports a warning and does **not** silently fall back to `MANAGER_MAIL` or overwrite the file. `/change_manager_email` shows the current address and source, `/change_manager_email <email>` validates and atomically saves a new override, and `/change_manager_email reset` removes the override to restore `MANAGER_MAIL`.

Delivery order and failure handling:

1. The refund record is appended or updated first.
2. The email is attempted.
3. Delivery metadata is appended to the record's `email_notifications` list (without changing `decision`, `manager_review`, case ordering, or existing record timestamps).

Each audit entry has `kind` (`manager_pending`, `customer_approved`, or `customer_rejected`), `recipient`, `status` (`sent`, `failed`, or `skipped`), `timestamp`, `error`, and optionally `provider_id` when a custom/mocked sender supplies one. Missing Gmail SMTP configuration (`GMAIL_ADDRESS` or `GMAIL_APP_PASSWORD`), an invalid/corrupt manager settings file, an SMTP authentication/network/delivery failure, an invalid/refused recipient, or a legacy case without a customer email never rolls back or alters the saved decision: the record stays intact, the chat response includes an `Email warning`, and the audit entry records `failed` (or `skipped` for a legacy case with no customer email). Authentication failures remind staff to use a Google App Password, not the normal Gmail password. There are no automatic retries or send queue; retrying the same duplicate request sends no new mail. Gmail credentials, API keys, email bodies, and secrets are never logged.

#### Offline self-tests

```bash
./refund_venv/bin/python chatbot_refund.py --self-test
node --test ink_chat/sse.test.js ink_chat/stream_state.test.js ink_chat/tone.test.js ink_chat/cases.test.js ink_chat/memory.test.js ink_chat/email.test.js
```

The Python self-test uses fake Gemini streams and mocked email delivery and SMTP (no real emails are sent) and covers incremental reply extraction, split JSON escapes, SSE chunk boundaries, truncated/blocked/malformed streams, retry classification, bounded retry and failover, reset behavior on partial failures, product eligibility/context/correction, customer-email validation/requirement, manager pending/approval/denial/resumability, tone selection/custom-tone safety/tone invariance, Case Board classification/filtering/sorting/missing/corrupt/read-only behavior, diary auto-creation/manual editing/validation/filtering/compression/3000-character limit/corruption/commands, memory lifecycle across answer/ask/evaluate/manager turns, partial/malformed/failover write safety, tone separation, restart persistence, concurrent atomic writes, refund storage integrity, duplicate protection, manager email settings/precedence/corruption, Gmail SMTP host/port/SSL/authentication/message shape/error handling, all notification triggers and no-send paths, delivery-failure resilience, email audit/order preservation, legacy records, and the authenticated local HTTP endpoints. No live API key or real email delivery is required. The Node tests cover SSE chunk boundaries, the frontend stream-state machine (status phases, reset clearing, and failure input restoration), local `/tone` command parsing/formatting, Case Board `/cases`/`/case` parsing and models, `/memory` parsing/display, and `/change_manager_email` parsing/display.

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
   - the SOP text plus the base assistant/authority rules, the active personality/tone block, and the bounded local diary context (when memory is enabled) as the system instruction,
   - the conversation history plus pending manager-case summaries,
   - a JSON response schema for `{ reply, action, refund, manager, memory }`.
4. The backend parses Gemini's SSE events incrementally and extracts only the top-level JSON `reply` string, correctly handling escapes and multi-byte UTF-8 split across network chunks. It forwards reply text to the UI as SSE `delta` events, status changes as `status` events (`generating`, `retrying`, `switching`), explicit clears as `reset` events, and the authoritative result as a `final` event. Structured fields, braces, and partial JSON are never sent as reply text.
5. Only after Gemini finishes with `finishReason: STOP` and the complete JSON parses does the backend run validation and business logic:
   - Product eligibility is classified deterministically in Python (not left to the prompt). Missing/ambiguous products trigger only a product-clarification question; ineligible non-food/non-drink products get a polite refusal with no other refund questions, no verdict, and no record. The ineligible context is preserved if staff supplies more details, and an explicit product correction makes the conversation eligible again.
   - Customer email is required for every new refund request; the backend validates it and asks a follow-up instead of evaluating when it is missing or invalid.
   - When all request fields (including a valid customer email) are present, `refund.py`'s `evaluate_refund()` computes the verdict and a new record is appended to `refunds.json` (duplicate pending/terminal requests are recognized by signature and not logged twice). The backend then sends the appropriate notification through Gmail SMTP (manager for new `Ask manager`, customer for new `Approve`/`Reject`) and appends delivery status to `email_notifications`; notification failures warn in chat without changing the saved decision.
   - For `Ask manager` cases, the record stays pending with `manager_review.status = "pending"`. Later staff reports of an explicit, non-speculative manager approval or denial update the same record in place: the ID, original details, and customer reason are preserved; approval/denial timestamps and details are recorded. Customer claims, questions, speculation, and LLM-invented approval never count. Manager approval satisfies only rule 4 and cannot override failed SOP rules 1–3. After a successful terminal update, the customer receives the approval or rejection email (manager-approved-but-blocked cases receive a rejection). Repeated terminal updates and interrupted/failed streams never finalize or duplicate a case and send no email.
   - After the turn is finalized successfully, the backend validates and applies the structured `memory` update (if any) to the local diary. The memory field is stripped from conversation history.
6. Retryable Gemini failures (`429`/`500`/`502`/`503`/`504`, timeouts, connection failures) are retried with bounded exponential backoff and jitter on the primary model, then the fallback model. Permanent errors and malformed/schema-invalid responses abort immediately. If a failure happens after partial text was emitted, the backend sends `reset`, the UI clears the incomplete text, and the fallback generation streams into the same assistant message without concatenation. If every model fails, the backend sends `error`; the UI shows a clear failure, clears incomplete output, restores the staff message to the input box, and re-enables input. No refund is evaluated, logged, or added to conversation history on a failed stream, and the service lock is always released on errors or client disconnects.
7. If details are missing or invalid, the backend asks follow-up questions instead of evaluating.
8. Pending manager cases are reloaded from `refunds.json` at backend startup and after `/reset`, so an `Ask manager` case can be resumed later (including after restarting the app) without creating a second ID or record. Pending cases are only transitioned to terminal by a completed, validated stream.
9. `POST /chat` remains available as a non-streaming JSON endpoint that returns the same final payload by consuming the streaming service internally.
10. `/tone` commands are parsed locally by the UI and handled through authenticated local control endpoints (`GET /tone` for the catalog, `POST /tone` for a selection). They are never sent to Gemini as chat messages and do not modify conversation history, pending cases, or refund records. The tone is held in backend session state, applied when the system instruction is built once per request, and reused unchanged across all retries and fallback models. `/reset` and `/clear` preserve the selected tone; starting a new app process restores `Default`. General conversation messages still flow through the same structured JSON/SSE pipeline with `action="answer"` and are not forced into the refund flow.
11. `/cases`, `/cases pending|all|resolved`, and `/case <ID>` are parsed locally by the UI and call authenticated read-only backend endpoints (`GET /cases?filter=...`, `GET /cases/<ID>`). The backend reads a fresh snapshot from `refunds.json` through `RefundStore.records()`; it never writes, repairs, or generates IDs. Missing storage is an empty board; corrupt storage returns an error and is left untouched. The UI renders the compact Case Board or full case record (including SOP checks, manager review, recorded history, and any extra existing fields) and optionally shows a startup notice for unresolved cases without opening the board.
12. `/memory` commands are parsed locally by the UI and call authenticated local diary endpoints (`GET /memory` for status/show, `POST /memory` with `on`, `off`, or `clear`). The backend owns `data/yorha_diary.json` (or `YORHA_DIARY_FILE`), auto-creates it, filters/validates updates, and writes atomically under a shared per-path lock. Memory is contextual only and never overrides the SOP, deterministic logic, safety boundaries, or `/tone`; when disabled it is not injected or updated, and corrupt files are reported without automatic overwrite until `/memory clear` or manual repair. All diary operations are local-only and never sent to Gemini as chat messages.
13. `/change_manager_email` commands are parsed locally by the UI and call authenticated local endpoints (`GET /manager-email`, `POST /manager-email` with `set` or `reset`). The backend validates the address and persists only `manager_email` and `updated_at` in `data/email_settings.json` (or `EMAIL_SETTINGS_FILE`) using an atomic replace. Manager notifications resolve a valid saved override before `MANAGER_MAIL`; corrupt settings warn and are not silently replaced. Gmail SMTP sends happen only after a new case is saved or a pending case is resolved, and only delivery metadata (never bodies or credentials) is stored in the refund record.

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
      "customer_email": "customer@example.com",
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
      "model": "gemini-3.8-flash",
      "email_notifications": [
        {
          "kind": "customer_approved",
          "recipient": "customer@example.com",
          "status": "sent",
          "timestamp": "2026-12-21T13:28:57+05:30",
          "error": null,
          "provider_id": "re_123456"
        }
      ]
    }
  ],
  "updated_at": "2026-12-21T13:28:57+05:30"
}
```

Records created by earlier versions (without `product`, `customer_reason`, `customer_email`, `email_notifications`, or `manager_review`) remain readable and compatible; legacy records without a customer email are not backfilled and their manager resolution records a `skipped` customer notification with a warning. `Ask manager` records include a `manager_review` object that tracks the pending state and later decision, for example:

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

- `.env`, `Cafe refund SOP.pdf`, `refunds.json`, `data/` (the local YoRHa diary and manager email settings), `ink_chat/node_modules/`, and `refund_venv/` are intentionally gitignored.
- The local diary is per installation/computer and is never synchronized or uploaded. Set `YORHA_DIARY_FILE` to place it elsewhere; the default is `data/yorha_diary.json`.
- The manager notification address defaults to `MANAGER_MAIL` in `.env`; `/change_manager_email <email>` saves a local override in `data/email_settings.json` (set `EMAIL_SETTINGS_FILE` to move it). Notifications are sent via Gmail SMTP using `GMAIL_ADDRESS` and a Google App Password in `GMAIL_APP_PASSWORD` (never the normal Gmail password). Notification failures are warnings, not refund failures: the saved decision remains authoritative.
- The chatbot is a decision aid; staff should follow store policy and manager guidance where applicable.
- For debugging backend/Gemini issues, run with `CHATBOT_DEBUG=1`; details are written to `/tmp/opencode/refund_chatbot_debug.log`.
