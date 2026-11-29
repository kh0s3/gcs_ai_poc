# GCS Computer Pro — Multi-Agent CPaaS Simulator (PoC)

> **M510 – AI Application in the Market** · LU Hadath · MIAI 2026/2027
> Proof of Concept for the CPaaS AI integration use case at **GCS Computer Pro**, a major Lebanese IT & hardware supplier (laptops, servers, printers, Hikvision security, APC UPS/solar, networking, cables) serving walk-in, B2B and corporate clients.

---

## 1. Why this project

| Pain point (current state) | PoC answer |
|---|---|
| Clients write in Arabic, French, English and **Lebanese Arabizi**, often mixed, with slang to signal urgency or anger | LLM-based normalization + sentiment scoring in the `Atlas` supervisor |
| Hard-coded keyword scripts fail at entity extraction (models, quantities, serials) | Gemini structured outputs (Pydantic v2) |
| Response times are consistently late; manual routing | Multi-agent routing + autonomous handling of routine cases |
| Knowledge is tribal (oral), no PII masking, no AI governance (AI readiness 1.6 / 5) | Static RAG for tribal knowledge, PII vault, deterministic handoff rules |

The AI is an **intermediary, never the final authority** on sensitive tasks (non-hot pricing, order readiness, RMAs). The PoC must reach **95 % routing and guardrail accuracy** in an isolated simulator before going live.

## 2. Architecture (overview)

```text
 Inbound channel adapters (simulated)          Internal staff (simulated email bus)
 WhatsApp text · voice note (mock STT) · Email   Pricing Mgr · Procurement · Sales · Stock · Techs · CS Lead
                │                                             ▲            │ replies wake paused agents
                ▼                                             │            ▼
        ┌──────────────────┐   route   ┌─────────┐  ┌─────────┐  ┌─────────┐
        │ ATLAS supervisor │──────────▶│ BRIDGE  │  │ COURSE  │  │  DOCK   │
        │ PII mask · inject│           │ quotes  │  │ orders  │  │ tickets │
        │ firewall · norm. │           │ & stock │  │ & ETAs  │  │ & RMA   │
        │ sentiment · FAQ  │           └────┬────┘  └────┬────┘  └────┬────┘
        └────────┬─────────┘                └─────── SQLite (live state) ──┘
                 │ static FAQ only                 pending_actions ◀── APScheduler SLA nudger
                 ▼
         ChromaDB static RAG (scoped by agent)
```

### 2.1 Agents
| Agent | Role | Hard guardrails |
|---|---|---|
| **Atlas** | Supervisor / entry point. PII masking, prompt-injection sanitizing, Arabizi/FR/AR normalization, sentiment & urgency, general FAQs via static RAG | Never answers pricing, stock, warranty or ticket questions. Human request or extreme anger/vulgarity → `ai_locked = True` + escalate to CS Lead |
| **Bridge** | Availability checks & quotations | Asks for missing quantity/urgency. Prices only `hot_models` autonomously; everything else → email Pricing Manager (CC Procurement), `WAITING_INTERNAL`, quote sent only after reply |
| **Course** | Accepted quote → draft sales order, ETA tracking | Anti-fraud quote verification against `quotes`; never says "ready" without Stock-team email confirmation; SLA reminders |
| **Dock** | Troubleshooting, warranty, RMA tickets | Asks for model/serial; checks `products_warranty` & `tickets`; never invents repair status or authorizes RMA without technician email |

### 2.2 Data, RAG & SLA design
- **One SQLite DB** (`data/gcs_poc.db`) through SQLModel/SQLAlchemy, `DATABASE_URL` in `.env` (1-line switch to PostgreSQL). `WAL` + `busy_timeout=5000` on every connection.
- **Tables:** `pii_vault`, `sessions`, `products_inventory`, `hot_models`, `products_warranty`, `quotes`, `draft_orders`, `tickets`, `pending_actions`.
- **Legacy CSVs** in `data/legacy_exports/` are read-only bulk imports — never live state.
- **Static RAG** (ChromaDB, `agent_scope` metadata filter) holds only tribal knowledge: store policies, shipping/ETA guidelines, Arabizi glossary, quoting & warranty rules. **Live stock, prices, quotes and tickets always come from SQLite tools.**
- **Config, not RAG:** staff emails (`config/staff_directory.json`) and handoff thresholds (`config/handoff_rules.yaml`).
- **SLA tracker:** APScheduler polls `pending_actions` (`WAITING_INTERNAL` and overdue) → reminder email; `reminder_count >= 2` → escalate to CS Lead. `DEMO_FAST_SLA=true` shrinks deadlines to ~20–30 s for demos.

### 2.3 Security guardrails
- **PII hashing:** `+961` phones, emails and names → deterministic salted SHA-256 tokens (e.g. `CLIENT_8841`) stored in `pii_vault`; only masked text reaches the LLM.
- **Prompt-injection firewall:** Atlas sanitizes inbound payloads before any downstream LLM call.
- **Rate limiting:** per-client message limits to prevent Denial-of-Wallet via WhatsApp spam.
- **Table boundaries:** each agent's `@tool` wrappers enforce which tables it may read/write.

### 2.4 Simulated vs. extension-ready
WhatsApp, client email and internal staff email are **simulated** (CLI + Streamlit). Channels and the email bus sit behind adapter interfaces so real **WhatsApp Business API, Gmail API and voice transcription** can be plugged in later without touching the agents.

## 3. Tech stack
Python 3.12 (`.venv`) · LangGraph · Pydantic v2 · Google Gemini via `langchain-google-genai` (`gemini-3.8-flash` for reasoning, `gemini-3.5-flash-lite` for high-volume steps) · SQLModel/SQLite (WAL) · ChromaDB (local ONNX embeddings) · APScheduler · Streamlit · pytest

**LLM resilience:** `LLM_MODE=mock` gives a deterministic offline LLM for tests; with `LLM_AUTO_FALLBACK_ON_429=true` the app switches to mock automatically if Gemini returns HTTP 429 / quota errors mid-demo, and the Streamlit UI offers a 1-click Gemini ⇄ Mock toggle.

## 4. Project structure (target)
```text
gcs_ai_poc/
├── config/            staff_directory.json, handoff_rules.yaml
├── data/              legacy_exports/, rag_docs/, raw_transcripts/
├── scripts/           01_init_mock_db.py, 02_transcript_miner.py
├── core/              database, models, security, state_tracker, email_bus, rag_engine
├── agents/            schemas, atlas, bridge, course, dock
├── tests/             pytest suites per phase
├── graph.py           LangGraph workflow + SqliteSaver checkpointer
├── eval_runner.py     95 % accuracy gate over golden_eval_dataset.jsonl
└── app.py             Streamlit dual-inbox simulator
```

## 5. Setup
```powershell
py -3.12 -m venv .venv                       # Python 3.12 is required (3.14 breaks chromadb/hnswlib)
.venv\Scripts\python.exe --version           # -> Python 3.12.x
.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env                       # then set GOOGLE_API_KEY, PII_HASH_SALT

.venv\Scripts\python.exe scripts\01_init_mock_db.py --reset   # build + seed data/gcs_poc.db
.venv\Scripts\python.exe -m pytest                         # full test suite
```

## 6. Phase 1 — Data layer & security (implemented)

### 6.1 Database (`core/database.py`, `core/models.py`)
- `create_db_engine()` resolves `DATABASE_URL` against the project root and registers a `connect` event that runs `PRAGMA journal_mode=WAL`, `busy_timeout=5000`, `foreign_keys=ON`, `synchronous=NORMAL` on **every** new SQLite connection. A test proves a second engine can read while a write transaction is open.
- All timestamps are timezone-aware UTC, which maps directly to PostgreSQL `timestamptz`.

| Table | Purpose | Notes |
|---|---|---|
| `pii_vault` | token ⇄ raw PII | only `cs_lead` / `management` may unmask |
| `sessions` | per-conversation state | `ai_locked`, `lock_reason`, sentiment, urgency, active agent |
| `products_inventory` | live stock per SKU | `supplier_cost_usd` is confidential and never exposed by tools |
| `hot_models` | fixed-price items Bridge may quote alone | `max_autoquote_qty` caps autonomous quoting |
| `products_warranty` | serial-level warranty registry | purchase date, end date, coverage, exclusions, RMA policy |
| `quotes` | issued quotes | HMAC `signature` over price/qty/client/expiry, used by Course's anti-fraud check |
| `draft_orders` | orders built from verified quotes | `stock_confirmed` set only by a Stock-team email |
| `tickets` | repair / warranty cases | `rma_authorized` set only by a technician email |
| `pending_actions` | everything waiting on a human | spec columns + `action_type`, `last_reminder_at`, `resolved_at` |

### 6.2 Security (`core/security.py`)
| Control | How it works |
|---|---|
| **PII masking** | Emails → Lebanese phones (`+961`, `00961`, `03…`, `7x…`, `81…`, landlines; validated by length/prefix) → names (WhatsApp profile name, "my name is / esmi / je m'appelle / ana X", email signatures, `اسمي`). Each value is normalized, then HMAC-SHA-256 with `PII_HASH_SALT` → deterministic tokens such as `CLIENT_5559`, `PHONE_…`, `EMAIL_…`, `NAME_…`. The same number in any format maps to the same token. Product codes and serials are left untouched. |
| **Prompt-injection firewall** | 13 rules (EN/FR/Arabizi): instruction override, role hijack, prompt leak, fake `<system>` tags, jailbreak modes, price manipulation, supplier-cost exfiltration, state tampering, SQL payloads, code fences. HIGH matches are redacted to `[REDACTED_INSTRUCTION]`, MEDIUM ones add to a score, and the message is flagged at score ≥ 3. Unicode NFKC normalization plus zero-width stripping defeats simple obfuscation, and payloads are capped at 2,000 chars. `wrap_untrusted()` fences client text as data for the LLM. |
| **Rate limiting** | Thread-safe sliding window per client token (`RATE_LIMIT_MAX_MSGS` per `RATE_LIMIT_WINDOW_SECONDS`) against Denial-of-Wallet spam. |
| **Quote signing** | `sign_payload` / `verify_signature` (constant-time compare) detect any altered price, quantity, client or expiry. |

### 6.3 Mock data (`data/legacy_exports/`, `scripts/01_init_mock_db.py`)
- **34 SKUs** across laptops (Asus Vivobook/TUF/ROG, Lenovo ThinkPad, HP), servers (Dell PowerEdge, HPE ProLiant), printers (HP, Canon, Epson), Hikvision cameras/NVR/DVR/PTZ, APC UPS, solar (inverter, panels, LiFePO4), networking (TP-Link, MikroTik, UniFi, Cisco), cables, monitors, projectors and money counters. Stock levels include out-of-stock and low-stock items.
- **12 hot models** with fixed USD prices; **6 sold serials**, some in warranty and some expired.
- **Live mock state:** 4 quotes (a valid hot-model quote, one **expired by date while its status still says ISSUED** to test the date check, a Pricing-Manager-approved B2B server quote, one converted to an order), 1 draft order and 3 tickets (open, in repair, resolved).
- All clients are fictional; their PII is tokenized at import, so business tables only contain `CLIENT_xxxx`. Staff addresses use the reserved `.example` domain.

### 6.4 Tests (`tests/`, 56 passing)
`test_database.py` (pragmas on every connection, 9 tables, required `pending_actions` columns, WAL concurrent read, rollback), `test_security.py` (phone normalization matrix, deterministic tokens, name patterns in EN/FR/Arabizi/Arabic, no false positives on products and serials, role-guarded unmask, 10 attack types, 7 benign multilingual messages, obfuscation, rate limiter, signature tampering), `test_seed.py` (counts, idempotency, category coverage, foreign-key integrity, no raw PII outside the vault, valid signatures, warranty mix).

## 7. Build log

| Step | Status | What was done |
|---|---|---|
| **Step 0 — Environment, Git & LLM check** | ✅ Done | Detected Windows 11 with Python 3.14 (global) and 3.12; created `.venv` on **Python 3.12.10**; pointed VS Code at it; added `.gitignore`, `.env.example`, draft `requirements.txt`, `tracker.md` and this README; confirmed git `main` + `origin`. LLM: **Google Gemini** via an AI Studio API key. |
| **Phase 1 — DB, models, security, seed data** | ✅ Done | `core/settings.py`, `core/database.py` (WAL engine), `core/models.py` (9 tables), `core/security.py` (PII vault, injection firewall, rate limiter, quote signing), 3 legacy CSVs, `scripts/01_init_mock_db.py`, 56 pytest tests passing. |
| Phase 2 — Config, static RAG docs, transcripts, `rag_engine` | ⏳ Next | |
| Phase 3 — Agents + LangGraph | ⬜ | |
| Phase 4 — Email bus + SLA tracker | ⬜ | |
| Phase 5 — Miner, eval gate, Streamlit UI | ⬜ | |

## 8. Reference documents
- *AI Integration in the Market — Use Case* (Word report): readiness assessment, architecture, handoff matrix, PoC strategy, 6-month roadmap.
- *CPaaS — Use Case* (slide deck): summary of the above.
