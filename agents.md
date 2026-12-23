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
│   ├── stream_state.test.js # Offline frontend stream-state tests
│   ├── tone.js           # Local /tone parsing and display helpers
│   ├── tone.test.js      # Offline /tone command tests
│   ├── cases.js          # Local /cases and /case parsing + board/detail models
│   ├── cases.test.js     # Offline Case Board command/model tests
│   ├── memory.js         # Local /memory parsing + diary display helpers
│   ├── memory.test.js    # Offline /memory command/display tests
│   ├── email.js          # Local /change_manager_email parsing + display helpers
│   ├── email.test.js     # Offline manager-email command tests
│   └── theme.js          # NieR: Automata palette and glyphs
├── refunds.json          # Runtime log of evaluated refunds (created on first refund)
├── data/                 # Local runtime data: YoRHa diary + email settings (gitignored)
├── agents.md             # This guide
└── refund_venv/          # Local Python virtual environment (not committed)
```

## Environment
- Python: 3.10+ (developed/tested with Python 3.14 in `refund_venv`)
- Dependencies: none (standard library only; Gmail SMTP calls use `smtplib`, `ssl`, and `email`)
- Virtual environment: `refund_venv`
- `.env` keys: `API_KEY` (Gemini), `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` (Gmail SMTP notifications; use a Google App Password, never the normal Gmail password), `MANAGER_MAIL` (default manager recipient). Optional: `EMAIL_SETTINGS_FILE` overrides `data/email_settings.json`, `YORHA_DIARY_FILE` overrides `data/yorha_diary.json`. A template is in `.env.example`.

### Setup
```bash
python3 -m venv refund_venv
```

No `pip install` is required. For email notifications, enable 2-Step Verification on the `GMAIL_ADDRESS` account, create a Google App Password (Google Account → Security → App Passwords), and set `GMAIL_APP_PASSWORD` to that 16-character value. Never use the normal Gmail password; credentials are read only by the backend and never sent to Gemini or displayed in the Ink UI.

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
- **Required customer email:** every new refund request must include a valid customer email before evaluation. Gemini extracts `refund.customer_email`; Python validates it, asks a follow-up when missing/invalid, and refuses evaluation until supplied. The email is notification metadata only, outside `RefundRequest` and duplicate signature. Legacy records without `customer_email` remain readable and are not backfilled.
- **Gmail SMTP email notifications:** after a new record is appended or a pending manager case is resolved, the backend sends the appropriate email through Gmail SMTP (`smtp.gmail.com`, port `465`, SSL) using `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` via standard-library `smtplib`, `ssl`, and `email`, with a bounded timeout. The `From` address is `GMAIL_ADDRESS`; recipients are validated arbitrary customer/manager addresses. Use a Google App Password, never the normal Gmail password. Triggers: new `Ask manager` → manager only (`manager_pending`); new `Approve`/`Reject` → customer only (`customer_approved`/`customer_rejected`); manager resolution → customer approval/rejection, with manager-approved-but-rules-1–3-failed producing a rejection email. No email for ordinary turns, pending updates, duplicates, repeated terminal updates, or startup. Delivery is recorded in each record's `email_notifications` entries (`kind`, `recipient`, `status` `sent`/`failed`/`skipped`, `timestamp`, `error`, optional `provider_id`) via `RefundStore.update` after the record is saved; audit updates must not change `decision`, `manager_review`, case ordering, or existing record timestamps. Email failures/config corruption never roll back or alter the saved decision; they return `warnings` shown in chat and record `failed`/`skipped` status. No automatic retries or send queue. Credentials, API keys, email bodies, and secrets are never logged.
- **Manager notification recipient (`/change_manager_email`):** `EmailSettingsStore` persists only `manager_email` and `updated_at` in `data/email_settings.json` (or `EMAIL_SETTINGS_FILE`) with atomic replace. Precedence: valid saved override > `MANAGER_MAIL`; missing file uses env. Corrupt settings warn and do not silently fall back or overwrite until fixed/reset. Auth-protected local endpoints `GET /manager-email` and `POST /manager-email` (`set`/`reset`) back the local UI command `/change_manager_email`, `/change_manager_email <email>`, and `/change_manager_email reset`.
- **Resumable manager cases:** `Ask manager` is pending (`manager_review.status = "pending"`); `Approve` and `Reject` are terminal. Pending cases are loaded from `refunds.json` at startup/reset and resumed by explicit staff reports without a new ID/record. Approval/denial update the existing record in place (preserving ID, original details, `customer_reason`) and record timestamps/details. Customer reasons, speculation, questions, hearsay, and LLM-invented approval never count as manager approval. Manager approval satisfies only the manager-approval rule and cannot bypass failed SOP rules 1–3. Repeated terminal updates and failed/interrupted SSE responses never re-process, duplicate, or finalize pending cases.
- **Configurable personality (`/tone`):** built-ins are `default`, `angry`, `tsundere`, `sarcastic`, `professional`, `chaotic`, and `friendly`; `/tone reset` aliases default; `/tone custom <description>` defines a session-only style. The backend owns the active tone in `ChatService.tone` and exposes authenticated local control endpoints `GET /tone` and `POST /tone`. The UI parses `/tone` locally (`ink_chat/tone.js`), never sends it to Gemini as a chat message, and shows a system message plus the active tone in the header. Tone is a subordinate style layer in the system instruction: it never changes product eligibility, extraction, SOP rules, verdicts, manager approval, IDs, records, or duplicate protection. Custom descriptions are normalized, capped at 500 characters, JSON-quoted, and explicitly marked style-only. Tone survives ordinary messages, `/clear`, `/reset`, retries, and failover; it resets to default on a new launch.
- **Read-only Case Board (`/cases`, `/case <ID>`):** local UI commands backed by authenticated read-only endpoints `GET /cases?filter=unresolved|pending|all|resolved` and `GET /cases/<ID>`. The backend reads a fresh `RefundStore.records()` snapshot per request and never mutates records, repairs storage, or generates IDs. Status derives only from existing `decision`/`manager_review.status`: `Ask manager` without manager approval/denial is `PENDING` (unresolved/pending filter); `Approve`/`Reject` and manager-approved/denied records are resolved; unrecognized decisions are `UNKNOWN` for review. The compact board shows ID, product, amount, payment method, purchase date, status, last update when available, and outstanding action; `/case <ID>` shows full record (including `customer_email`), SOP checks, manager review, `manager_review.notes` history, `email_notifications` delivery history, and any extra existing fields without inventing values. Missing `refunds.json` is an empty board and is not created; corrupt/unexpected storage returns a clear error untouched. Cases sort newest-first deterministically with undated records last. At startup, unresolved cases produce an optional system notice (`SYSTEM // N unresolved refund case(s). Use /cases to inspect.`) without opening the board.
- **Local YoRHa diary (`/memory`):** a per-installation diary at `data/yorha_diary.json` (override with `YORHA_DIARY_FILE`), separate from `refunds.json`, auto-created as human-readable indented JSON, gitignored, local-only (never synced/uploaded), manually editable, and restart-persistent. Fields: `operator_summary` (short neutral provisional impression), `communication_preferences` (confirmed/repeated), `recurring_context` (neutral operational), `recent_observations` (tentative). Python enforces a hard 3000-character prompt cap and compresses/deduplicates stored entries. Gemini returns a `memory` object in the same structured response (no extra call); the backend filters secrets, sensitive personal data, unsupported personality assumptions, derogatory judgments, contact data, and duplicated customer/bill/payment/refund data, then applies valid updates atomically only after a complete successfully parsed/finalized turn (including `answer`, `ask`, `evaluate`, and manager-review turns). Partial/interrupted/failed streams, malformed JSON, and failed validation write nothing. Diary context is quoted as tentative and subordinate to system rules, SOP/refund logic, safety boundaries, and `/tone`. Disabled memory is not injected or updated and the file is kept until `/memory clear`; a corrupt diary is reported and paused without auto-overwrite until `/memory clear` or manual repair. `/memory clear` preserves the current on/off setting (corrupt clears to enabled/empty).
- **General conversation with refund authority:** the base system instruction explicitly allows ordinary questions, unrelated topics, explanations/examples, jokes, and general advice without forcing refund callbacks or redirecting every message. Café policy still comes only from the SOP; deterministic Python logic remains authoritative.
- UI theme: NieR: Automata (charcoal/beige/crimson, YoRHa terminal styling) in `ink_chat/theme.js` + `ink_chat/cli.js`. The status line distinguishes generating, retrying, switching models, complete, and failed states.
- Commands: `/help`, `/clear` (reset chat, keeps `refunds.json`, tone, and diary), `/quit`, `/tone` (show), `/tone list`, `/tone <name>`, `/tone custom <description>`, `/tone reset`, `/cases` (unresolved), `/cases pending`, `/cases all`, `/cases resolved`, `/case <ID>`, `/memory` (status), `/memory show`, `/memory on`, `/memory off`, `/memory clear`, `/change_manager_email` (show), `/change_manager_email <email>` (save override), `/change_manager_email reset` (restore `MANAGER_MAIL`); PgUp/PgDn scrolls the transcript, ↑/↓ recalls sent messages.
- Requires Node.js (dependencies in `ink_chat/node_modules`; delete `ink_chat/node_modules` and the launcher will run `npm install` again).
- Offline checks: `./refund_venv/bin/python chatbot_refund.py --self-test`, `./refund_venv/bin/python refund.py --self-test`, and `node --test ink_chat/sse.test.js ink_chat/stream_state.test.js ink_chat/tone.test.js ink_chat/cases.test.js ink_chat/memory.test.js ink_chat/email.test.js`.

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
- **Frontend (`ink_chat/cli.js`, `ink_chat/sse.js`, `ink_chat/stream_state.js`, `ink_chat/tone.js`, `ink_chat/cases.js`, `ink_chat/memory.js`, `ink_chat/email.js`):** decodes streaming bytes with `TextDecoder`, parses SSE incrementally, applies each event to the pure stream-state machine, updates one assistant placeholder per delta, clears it on `reset`, and reconciles it with the final event. The status line shows generating/retrying/switching/complete/failed phases. On complete failure, the placeholder is removed (incomplete output is never presented as success), a clear system error is shown, and the original user message is restored to the input box. `/tone`, `/cases`, `/case`, `/memory`, and `/change_manager_email` are intercepted before chat sending and talk only to the local authenticated control endpoints; the frontend never reads `refunds.json`, the diary file, or the email settings file directly. Final responses render any `warnings` below the verdict/evaluation. The NieR theme/layout is unchanged apart from the active tone label in the header and the Case Board/detail boxes.
- **Tone/prompt layer (`chatbot_refund.py`):** `ToneSpec`/`BUILTIN_TONES`/`resolve_tone()`/`build_tone_instruction()` define the catalog and validation. `build_system_instruction()` places the SOP, base authority/general-assistant rules, and active tone block in the system instruction. `ChatService._build_turn()` builds it once per turn, so retries and fallback models receive identical instructions. `POST /tone` and `GET /tone` are auth-protected; `/reset` and `/clear` preserve the tone.
- **Case Board (`chatbot_refund.py`, `ink_chat/cases.js`, `ink_chat/cli.js`):** `classify_case()`, `case_summary()`, `build_cases_payload()`, and `find_case_detail()` derive read-only views from existing records. `ChatService.cases_payload()`/`case_detail()` call `RefundStore.records()` fresh; `BackendHandler` serves auth-protected `GET /cases` and `GET /cases/<ID>`. The UI intercepts `/cases`/`/case` locally, fetches the endpoints, and renders board/detail boxes; it never reads `refunds.json`. Startup checks `/cases?filter=unresolved` for the optional notice.
- **Local diary/memory (`chatbot_refund.py`, `ink_chat/memory.js`, `ink_chat/cli.js`):** `YorhaDiary` owns the local file, auto-creation, corruption handling, status payload, enable/disable/clear, and atomic updates under a shared per-path lock. `memory_text_allowed()`/`parse_memory_update()`/`merge_diary_update()`/`_compress_diary_snapshot()` filter, validate, deduplicate, and bound diary content; `build_memory_instruction()`/`render_diary_context()` inject the capped, quoted context. `ChatService._build_turn()` passes the diary instruction, `ChatService.chat_stream()` applies `parsed["memory"]` only after `_finalize_turn()` succeeds, and `_append_history()` strips the `memory` field. `GET /memory` and `POST /memory` are auth-protected. The UI intercepts `/memory` locally.
- **Email notifications (`chatbot_refund.py`, `ink_chat/email.js`, `ink_chat/cli.js`):** `normalize_email_address()`/`EmailValidationError` validate customer and manager addresses; `parse_extraction()` requires `customer_email`; `build_record()` stores it. `EmailSettingsStore` owns the atomic `data/email_settings.json` override (`manager_email`/`updated_at`) and resolves saved > `MANAGER_MAIL` with corrupt-file warnings. `send_gmail_email()` connects to `smtp.gmail.com:465` with `smtplib.SMTP_SSL` and an `ssl.create_default_context()`, logs in with `GMAIL_ADDRESS`/`GMAIL_APP_PASSWORD` (Google App Password, never the normal Gmail password), composes a plain-text `EmailMessage` (`From` = `GMAIL_ADDRESS`), and maps credential/address/auth/timeout/TLS/connection/refused-recipient failures to safe `EmailSendError` messages without credentials or bodies. `build_manager_pending_email()`/`build_customer_decision_email()` build templates; `EmailNotifier` returns `EmailDelivery` (`sent`/`failed`/`skipped`). `ChatService._deliver_notification()` sends after append/update and appends `email_notifications` through `RefundStore.update()`, returning warnings for failures. `GET /manager-email` and `POST /manager-email` are auth-protected; the UI intercepts `/change_manager_email` locally and renders warnings/email audit details in case records.

## Conventions & Notes
- **Single-file constraint:** keep the core decision CLI in `refund.py` unless there is a strong reason to split; chatbot work lives in `chatbot_refund.py` + `ink_chat/`. Do not rely solely on the Gemini prompt for product eligibility or manager approval; keep those checks deterministic in Python.
- **No external deps (refund.py):** standard library only. The chatbot backend also uses the Python standard library; its UI uses React Ink via npm in `ink_chat/`.
- **Streaming safety:** never evaluate partial JSON, never concatenate generations, emit `reset` before fallback output after a partial failure, never retry permanent/schema errors, and keep the SSE parser/extractor chunk-boundary safe. Failed/interrupted streams must never finalize pending manager cases, write refund records, update the diary, or send email. Add offline tests in `run_self_test()`, `ink_chat/sse.test.js`, `ink_chat/stream_state.test.js`, `ink_chat/tone.test.js`, `ink_chat/cases.test.js`, `ink_chat/memory.test.js`, and `ink_chat/email.test.js` when changing these paths.
- **Email safety:** customer email is required for new evaluations and validated in Python; legacy records without it stay readable and are not backfilled. Save/update the refund record before sending email, then append audit metadata only; email failures/config issues must never roll back or alter decisions, manager review, case ordering, or existing record timestamps, and must surface warnings in chat. Send only on the specified new-case/manager-resolution triggers (never ordinary turns, pending updates, duplicates, repeated terminal updates, or startup). Manager settings resolve saved override > `MANAGER_MAIL`, warn on corruption without silently falling back/overwriting, and store only `manager_email`/`updated_at`. Never log Gmail credentials, API keys, email bodies, or secrets; keep Gmail SMTP calls standard-library-only and bounded by timeout, and never expose credentials to Gemini or the React Ink UI. Use mocked SMTP/senders in all self-tests; never send real emails or make live network calls. Never use a normal Gmail password for SMTP—only a Google App Password in `GMAIL_APP_PASSWORD`.
- **Tone safety:** keep personality strictly style-only. Never let tone/custom text alter deterministic product eligibility, extraction, SOP interpretation, verdicts, manager approval, IDs, records, or duplicate protection. Never send `/tone` commands to Gemini as chat messages, and preserve tone across history/case/memory operations, retries, and failover. Built-in tone changes should be made in `BUILTIN_TONES` and covered by self-tests.
- **Case Board safety:** the frontend must never read `refunds.json` directly; all access goes through authenticated backend read-only endpoints. Never mutate records, repair storage, or generate IDs from Case Board code. Treat missing storage as an empty board and surface corrupt storage clearly without touching it. Preserve existing decision/manager-review semantics when deriving statuses.
- **Diary safety:** keep the diary separate from `refunds.json`, local-only, gitignored, and bounded under the Python-enforced 3000-character limit. Validate/filter memory before writing, apply only after complete successful parsed/finalized turns, and never write on partial/failed/malformed/validation-failure paths. Use atomic writes and the shared per-path lock. Disabled memory must not be injected or updated and the file must be kept until `/memory clear`; corrupt diaries must not be auto-overwritten. The diary block must remain quoted/tentative and subordinate to system rules, SOP/refund logic, safety boundaries, and `/tone`; no extra Gemini call may be added for memory.
- **Manager case integrity:** pending and terminal duplicate tracking are separate; terminal cases stay protected. `RefundStore.update()` updates records atomically in place preserving `id`/`created_at`, original details, and `customer_reason`.
- **Boundary interpretation (current):** "within 7 days of purchase" is treated as `days_since_purchase <= 7` (day 7 is eligible, day 8 is not). This is encoded in the self-tests.
- **Amounts:** parsed as decimal INR values; amounts above `₹500` require manager approval (`₹500` itself does not).
- **Safety:** the tool is a decision aid; staff should follow store policy and manager guidance where applicable.

## Change Checklist
When modifying the project:
1. Read the SOP (`Cafe refund SOP.pdf`) and confirm the intended behavior.
2. Update `refund.py` logic and/or prompts; keep `refund.py` deterministic and unchanged unless SOP logic changes.
3. Update `run_self_test()` cases (and Node tests for frontend behavior) to cover the change.
4. Run `./refund_venv/bin/python refund.py --self-test`, `./refund_venv/bin/python chatbot_refund.py --self-test`, and `node --test ink_chat/sse.test.js ink_chat/stream_state.test.js ink_chat/tone.test.js ink_chat/cases.test.js ink_chat/memory.test.js ink_chat/email.test.js`.
5. Update `README.md`/`agents.md` if behavior or commands changed.
