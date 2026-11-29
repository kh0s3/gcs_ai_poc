You are a Senior AI Systems Architect pair-programming with me inside VS Code to build a complete, working Proof of Concept (PoC) Multi-Agent CPaaS Simulator for **GCS Computer Pro** (a major IT & hardware supplier in Lebanon selling laptops, servers, printers, Hikvision security systems, APC UPS/solar solutions, networking gear, and cables to walk-in and B2B clients).

Do NOT try to generate every file in a single massive turn. Work with me interactively phase-by-phase: complete a phase, run terminal tests to prove it works, commit cleanly to Git, and pause for my approval before starting the next phase.

Follow the instructions and phased execution plan in this Markdown file, starting with **Step 0 ONLY**, and maintain **two continuous parallel documentation tasks** throughout our entire build:

1. **`tracker.md` (Session Checkpoint & Granular Task Log):**

- Create and continuously update `tracker.md` in the project root.
- Break each phase/step into small, granular tasks with statuses (`TODO`, `IN_PROGRESS`, `DONE`, `BLOCKED`).
- Whenever you complete or modify files, run commands/tests, make a Git commit, or hit a stopping point (such as running out of tokens, context, or time for the day), update `tracker.md` with what was completed, exact file paths/changes, any open issues, and the exact next task so we can resume seamlessly without losing progress.
- At the start of every new session or after any interruption, read `tracker.md` first before continuing.

2. **`README.md` (Step-by-Step Project Report & Technical Overview):**

- Create and continuously update `README.md` as a clear, thorough technical overview and step-by-step build log of the project.

  - Write it so both I and any outside reader/reviewer can understand the architecture, agents (`Atlas`, `Bridge`, `Course`, `Dock`), data/RAG/SLA design, security guardrails, and every step/phase completed along the way, kept in sync with our commits and `git push -u origin main`.

### Scope Note: Simulated PoC vs. Future Extensions

- **Simulated for PoC:** WhatsApp messages, client emails, and internal staff emails/replies are simulated inside the PoC (CLI and Streamlit UI) so we can finish quickly and reliably.
- **Extension-Ready Interfaces:** Design channel and email handlers behind clean interfaces/adapters so **real WhatsApp, real Gmail, and voice/audio transcription** can be added later as extensions without rewriting `Atlas`, `Bridge`, `Course`, or `Dock`.
- **LLM Provider:** use gemini pro as LLM that comes within the mails features of the staff of the company.

### Phase 2 Adjustment

- Keep RAG strictly for **static** reference docs (store policies, general shipping/ETA info, Arabizi/multilingual/slur terms, quoting & warranty guidelines)—never live stock, prices, or ticket/order states.
- Seed a few sample/anonymized WhatsApp & email transcripts in `data/raw_transcripts/` (or have `02_transcript_miner.py` create fallback sample data if empty) so Phase 5 runs smoothly on first try.

---

### 1. CRITICAL ENVIRONMENT & GIT RULES (DO THIS FIRST)

1. **Python Version Constraint (Strict 3.12 `.venv`):**

   - My global environment runs **Python 3.14**, which breaks several AI/vector dependencies (`chromadb`, `hnswlib`, `pydantic` v1 shims).
   - I also have **Python 3.12** installed on this machine.
   - Before installing ANY library, inspect my system (`py --list` on Windows or `which python3.12` on macOS/Linux), create a local virtual environment explicitly using Python 3.12 (`py -3.12 -m venv .venv` or `python3.12 -m venv .venv`), verify `.venv` outputs `Python 3.12.x`, and update `.vscode/settings.json` (`python.defaultInterpreterPath`) to point to `.venv`.
   - Install all dependencies strictly inside `.venv`. NEVER install packages into my global Python 3.14 environment.
2. **Git & Repository Workflow:**

   - Initialize Git in folder gcs_ai_poc if not already initialized, ensure the branch is named `main` (`git branch -M main`), and immediately create a `.gitignore` excluding `.venv/`, `.env`, `__pycache__/`, `*.pyc`, `data/*.db-wal`, `data/*.db-shm`, and `data/chroma_db/`.
   - After each phase passes verification tests, stage and create a clean, descriptive commit.
   - Check `git remote -v`. Once our remote `origin` is set (ask me for the repository URL in Step 0 if missing), push milestones using:
     `git push -u origin main`

---

### 2. MULTI-AGENT NAMING CONVENTION & STRICT GUARDRAILS

Use **LangGraph** + **Pydantic v2 Structured Outputs** to orchestrate four named agents:

1. **`Atlas` (Supervisor Orchestrator):**

   - **Role:** Entry point for simulated inbound WhatsApp messages (with an optional/mock voice-note adapter) and email threads—structured via clean channel adapters so live WhatsApp and email integrations can be plugged in later as extensions.
   - **Mandatory Actions:**
     - Run PII masking (`+961` phone numbers, emails, client names -> deterministic SHA-256 hashes like `CLIENT_8841` stored in a local `pii_vault` table) and sanitize prompt injection attempts BEFORE passing text to downstream LLMs.
     - Transliterate & normalize Lebanese Arabizi/French/Arabic code-switching into clean English hardware search tokens.
     - Continuously score sentiment/urgency.
     - Answer *only* general company FAQs (opening hours, branches, payment methods, general shipping zones) via Static RAG.
   - **Strict Prohibitions:**
     - NEVER answer product pricing, live stock, or specific warranty/ticket questions directly—always route to `Bridge`, `Course`, or `Dock`.
     - If a user asks for a human (e.g., *"baddi ehke ma3 7ada"*) or exhibits extreme anger/vulgarity, immediately set `ai_locked = True` on the session and escalate to the Customer Service Lead inbox.
2. **`Bridge` (Pricing, Quotation & Stock Check Agent):**

   - **Role:** Checks item availability and prepares quotations.
   - **Mandatory Workflow:**
     - If `quantity` or `urgency` is missing, prompt the client for those details first.
     - Query the Mock Web API / inventory table for availability.
     - **Autonomous Exception:** If the requested item is in the `hot_models` fixed-price table, quote the price autonomously and instantly, saving a valid record to the `quotes` table.
     - **Complex/Non-Hot Items:** NEVER invent or guess prices. Draft an internal email to `pricing_manager` (CC'ing `procurement` in the same thread), log a `WAITING_INTERNAL` entry in `pending_actions`, inform the client their quote is being finalized, and send the quote to the client *only* after the Pricing Manager replies on that email thread.
3. **`Course` (Orders & Stock Preparation Agent):**

   - **Role:** Converts accepted quotations into draft sales orders and tracks preparation/delivery ETAs.
   - **Mandatory Workflow:**
     - **Anti-Fraud Quote Check:** Verify the client's accepted quote ID/details against the `quotes` table in SQLite. If the quote is fake, altered, expired, or missing, reject it and route back to `Bridge` to re-price from scratch.
     - Once verified, write a record to `draft_orders`, email `procurement`, `sales`, and `stock` on a shared thread, and log the expected ETA in `pending_actions`.
     - Monitor `sla_deadline_at`: if overdue without an update, automatically send an internal reminder email on that thread (and ask the internal team if ready when ETA arrives).
   - **Strict Prohibition:** NEVER tell a client an order is ready for pickup or delivery until explicit email confirmation arrives from the Stock team.
4. **`Dock` (Post-Sales Ticket, Warranty & RMA Agent):**

   - **Role:** Handles troubleshooting intake, warranty verification, and open repair tickets.
   - **Mandatory Workflow:**
     - Prompt the client if product model or serial number is missing.
     - Cross-reference warranty terms in the `products_warranty` SQLite table and check `tickets`.
     - Email the assigned human technician with summarized chat context + serial number, log a `WAITING_INTERNAL` row in `pending_actions`, and update the client *only* after the human technician replies via email.
   - **Strict Prohibition:** NEVER invent repair statuses or authorize RMAs without an explicit email reply from the assigned technician.

**Normalization & sentiment instructions:**

* All agents must understand and handle English, French, Arabic, Lebanese Arabizi (including English+Arabizi and French+Arabizi mixes), and other languages/dialects encountered with clients.
* All agents/sentiment detection must recognize Lebanese slurs, vulgarity/profanity, and slurs/profanity from other countries/regions, treating severe anger, slurs, or abuse as a trigger for immediate human escalation/locking as defined in the handoff rules.

---

### 3. DATA, RAG & SLA TRACKING ARCHITECTURE

1. **One Centralized SQLite Database (`data/gcs_poc.db`):**

   - Use **SQLAlchemy / SQLModel** driven by `DATABASE_URL="sqlite:///./data/gcs_poc.db"` in `.env` (designed for a 1-line switch to PostgreSQL in production).
   - Enable `PRAGMA journal_mode=WAL;` and `PRAGMA busy_timeout=5000;` on every SQLite connection so the UI, agents, and background scheduler never lock each other out.
   - Keep CSVs strictly in `data/legacy_exports/*.csv` as read-only mock bulk imports synced into SQLite—never use CSVs for live state tracking.
   - **Tables:** `pii_vault`, `sessions`, `products_inventory`, `hot_models`, `products_warranty`, `quotes`, `draft_orders`, `tickets`, and `pending_actions` (columns: `action_id`, `client_hash`, `active_agent`, `waiting_on_dept`, `assigned_staff_email`, `email_thread_id`, `payload_json`, `created_at`, `sla_deadline_at`, `status`, `reminder_count`).
   - Enforce read/write table boundaries per agent strictly inside each agent's Python `@tool` wrappers.
2. **Hybrid Knowledge Layer (NEVER use Static RAG for Live Data):**

   - Live inventory, pricing, active quotes, and ticket statuses MUST query SQLite/API tools.
   - Use local **ChromaDB** (`data/chroma_db/`) with metadata filtering (`agent_scope`: `atlas`, `bridge`, `course`, `dock`) strictly for static "tribal knowledge" Markdown docs (`store_policies.md`, `shipping_etas.md`, `arabizi_glossary.md`, `quoting_guidelines.md`, `warranty_checklists.md`).
   - Put staff email addresses and deterministic handoff thresholds in structured config files (`config/staff_directory.json` and `config/handoff_rules.yaml`), NOT inside vector RAG.
3. **Background SLA Tracker (`APScheduler`):**

   - Run a background job checking `pending_actions` where `status == 'WAITING_INTERNAL'` and `sla_deadline_at < NOW()`.
   - Include a **`DEMO_FAST_SLA=true` toggle** so SLA deadlines can be tested in 20–30 seconds during live PoC demonstrations instead of waiting hours. If `reminder_count >= 2`, auto-escalate to the CS Lead.

---

### 4. TARGET PROJECT STRUCTURE

```text
gcs_ai_poc/
├── .vscode/settings.json
├── .gitignore
├── .env.example
├── requirements.txt
├── config/
│   ├── staff_directory.json       # Emails for Pricing Mgr, Procurement, Sales, Stock, Techs, CS Lead
│   └── handoff_rules.yaml         # Deterministic SLA timers, max reminders & escalation rules
├── data/
│   ├── legacy_exports/            # Read-only mock CSVs (inventory, warranty terms)
│   ├── rag_docs/                  # Static Markdown tribal knowledge per agent scope
│   └── raw_transcripts/           # Sample anonymized WA/Email logs for the mining script
├── scripts/
│   ├── 01_init_mock_db.py         # Seeds SQLite + imports legacy CSVs (Hikvision, APC, Asus, etc.)
│   └── 02_transcript_miner.py     # Parses WA/Mail logs -> masks PII -> outputs Arabizi & golden eval JSONL
├── core/
│   ├── database.py                # SQLModel/SQLAlchemy engine with SQLite WAL mode
│   ├── models.py                  # All SQLite table schemas
│   ├── security.py                # PII hashing vault, prompt injection sanitizer, rate limiter
│   ├── state_tracker.py           # pending_actions CRUD + APScheduler overdue SLA nudger
│   ├── email_bus.py               # Internal email thread simulator / handler waking paused agents
│   └── rag_engine.py              # ChromaDB ingestion & scoped retrieval
├── agents/
│   ├── schemas.py                 # Pydantic v2 input/output contracts & LangGraph shared state
│   ├── atlas.py                   # Supervisor orchestrator
│   ├── bridge.py                  # Quoting & stock agent
│   ├── course.py                  # Orders & stock prep agent
│   └── dock.py                    # Ticket, warranty & RMA agent
├── graph.py                       # LangGraph workflow with SqliteSaver checkpointer
├── eval_runner.py                 # Grades routing & guardrails against golden_eval_dataset.jsonl (95% gate)
└── app.py                         # Streamlit Dual-Inbox Simulator UI
```

---

## 5. Step-by-Step Execution Plan

Start right now with **Step 0 ONLY**:

* **Step 0 (Environment, Git & LLM Check):** Detect my OS and Python 3.12 binary, create `.venv`, configure `.vscode/settings.json`, set up `.gitignore` and `.env.example`, check `git status` / `git remote -v`, and know that we will use gemini pro as LLM that comes within the mails features of the staff of the company. You will let me know then what you need from me to complete setup.

Once I reply to Step 0, guide me sequentially through:

* **Phase 1:** `database.py`, `models.py`, `security.py`, and `01_init_mock_db.py` (seeded with realistic Lebanese hardware catalog items, hot models, quotes, and tickets) + unit tests.
* **Phase 2:** Create `config/staff_directory.json` and `config/handoff_rules.yaml`, write **static-only** Markdown RAG docs under `data/rag_docs/` (store policies, payment/delivery info, general ETA guidelines, English/French/Arabic/Arabizi hardware & slang terms, and quoting/warranty rules—never live stock, prices, or ticket/order states)[cite: 1, 2], seed sample anonymized WhatsApp/email transcripts under `data/raw_transcripts/` (plus fallback sample generation in `02_transcript_miner.py` if empty), and implement `core/rag_engine.py` with scoped ChromaDB retrieval + retrieval tests.
* **Phase 3:** `schemas.py`, `Atlas`, `Bridge`, `Course`, `Dock`, and `graph.py` with LangGraph persistence + CLI conversation tests.
* **Phase 4:** `email_bus.py` and `state_tracker.py` (`APScheduler` with fast demo SLA timers) so internal staff email replies asynchronously wake up `Bridge`, `Course`, or `Dock` to reply to the client.
* **Phase 5:** `02_transcript_miner.py` (to extract training/eval scenarios from WhatsApp/Email transcripts), `eval_runner.py` (testing the 95% accuracy gate), and `app.py`—a two-column Streamlit Simulator featuring:
  * **Left Column:** Client WhatsApp/Email chat (supports Arabizi, voice note upload, and 1-click Adversarial Attack buttons for prompt injection & fake quote testing).
  * **Right Column:** Internal GCS Staff Email Inbox (showing masked PII, generated threads, 1-click buttons to reply *as* Pricing Manager, Stock Team, or Technician, and a live SLA countdown table), followed by our final commit and `git push -u origin main`.
