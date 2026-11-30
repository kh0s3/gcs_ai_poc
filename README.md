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
├── core/              settings, config, database, models, security, rag_engine, state_tracker, email_bus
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
copy .env.example .env                       # then set GOOGLE_API_KEY, PII_HASH_SALT, QUOTE_SIGNING_KEY

.venv\Scripts\python.exe scripts\01_init_mock_db.py --reset   # build + seed data/gcs_poc.db
.venv\Scripts\python.exe -m core.rag_engine --reset           # build data/chroma_db (first run downloads the ~80 MB ONNX MiniLM model)
.venv\Scripts\python.exe -m pytest                            # full test suite
.venv\Scripts\python.exe -m pytest -m "not rag_local"         # skip the real-embedding retrieval tests
```

### 5.1 Windows Smart App Control (important)
This machine runs **Windows 11 Smart App Control**, which blocks unsigned executables and native extensions:

- **Always invoke tools as modules through the venv interpreter:** `python -m pytest`, `python -m streamlit run app.py`, `python -m pip …`, `python -m core.rag_engine …`. The generated `.venv\Scripts\*.exe` launchers (`pytest.exe`, `streamlit.exe`, …) are unsigned and get blocked.
- **SQLAlchemy** ships an unsigned Cython extension (`_util_cy`) that was blocked (`DLL load failed … An Application Control policy has blocked this file`). This was fixed permanently by reinstalling it in pure-Python mode:
  ```powershell
  $env:DISABLE_SQLALCHEMY_CEXT = "1"
  .venv\Scripts\python.exe -m pip install --force-reinstall --no-binary sqlalchemy sqlalchemy
  ```
- **chromadb / onnxruntime (Phase 2):** verified on 2026-11-30. `onnxruntime 1.32.0` and the chromadb 1.5.9 Rust bindings load fine, and persistent storage plus metadata-filtered queries work, so no fallback was needed. If a future update gets blocked, set `EMBEDDING_PROVIDER=hash` for offline tests or `gemini` for API embeddings; the code needs no change.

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
- **Live mock state:** 4 quotes (a valid hot-model quote with the 7-day validity from `handoff_rules.yaml`, one **expired by date while its status still says ISSUED** to test the date check, a Pricing-Manager-approved B2B server quote, one converted to an order), 1 draft order and 3 tickets (open, in repair, resolved).
- All clients are fictional; their PII is tokenized at import, so business tables only contain `CLIENT_xxxx`. Staff addresses use the reserved `.example` domain.

### 6.4 Tests (`tests/`, 56 passing)
`test_database.py` (pragmas on every connection, 9 tables, required `pending_actions` columns, WAL concurrent read, rollback), `test_security.py` (phone normalization matrix, deterministic tokens, name patterns in EN/FR/Arabizi/Arabic, no false positives on products and serials, role-guarded unmask, 10 attack types, 7 benign multilingual messages, obfuscation, rate limiter, signature tampering), `test_seed.py` (counts, idempotency, category coverage, foreign-key integrity, no raw PII outside the vault, valid signatures, warranty mix).

## 7. Phase 2 — Config, static RAG, transcripts (implemented)

### 7.1 Structured config, not RAG (`config/`, `core/config.py`)
| File | Contents |
|---|---|
| `config/staff_directory.json` | Departments (`pricing_manager`, `procurement`, `sales`, `stock`, `accounting`, `cs_lead`, `management`) and 3 technicians (`tech.cctv@`, `tech.laptops@`, `tech.power@`, the same addresses as the seeded tickets), all on `@gcs-poc.example`; `category_to_technician` for all 10 inventory categories; `thread_routing` per action type (QUOTE_APPROVAL → PM + CC procurement; ORDER_PREPARATION → stock + CC procurement & sales; TECH_UPDATE → category technician; HUMAN_HANDOFF → CS Lead). Only `cs_lead` / `management` may unmask PII. |
| `config/handoff_rules.yaml` | SLA timers per action type (real minutes + 20–30 s `DEMO_FAST_SLA` values), `max_reminders: 2` → escalate to CS Lead (management second level), Beirut business hours, lock triggers (human request, profanity/slur, threats, anger ≥ 0.85, 3-turn frustration streak, 2 injection attempts), Atlas allowed/forbidden topics, Bridge slots and quote rules (168 h hot-quote validity, PM max 336 h, prices excl. 11 % VAT, PM escalation reasons), Course quote checks and the stock-confirmation gate, Dock slots and technician-reply gate, rate limits. |

`core/config.py` validates both files with Pydantic v2 models (unknown technician/department references, non-`.example` emails or missing SLA rules fail at load) and exposes `route(action_type, category)`, `sla_window(action_type)` (respects `DEMO_FAST_SLA`) and `should_escalate(reminder_count)` for Phases 3–4.

### 7.2 Static RAG docs (`data/rag_docs/`)
The five Markdown docs were **drafted by the project owner**. Phase 2 kept every edge-case rule and only replaced the `fill-here` placeholders with realistic GCS Lebanon PoC values (plus small typo fixes in `store_policies.md`):

| Doc | Agent scope | Filled values (examples) |
|---|---|---|
| `store_policies.md` | atlas, bridge, course, dock | (already complete) Sarba HQ, hours, Fresh USD / LBP / Whish / OMT, 11 % VAT, 7-day sealed returns, DOA rules |
| `shipping_etas.md` | atlas, course | Zones A–D with districts (Sarba/Jounieh billed as Zone A), USD 3 / 5 / 8 flat fees with free-delivery thresholds, scheduled GCS fleet routes, **out-of-reach rule: if a zone is outside GCS fleet reach we can deliver with Aramex** (door-to-door or nearest Aramex branch), 2 PM dispatch cut-off, 1 / 1–2 / 2–4 business-day ETAs, 2–3 weeks air / 6–8 weeks sea imports, 24 h transit-damage window |
| `quoting_guidelines.md` | bridge, course | per-SKU `max_autoquote_qty` cap, 168 h validity (PM max 14 days), prices excl. 11 % VAT, labour/installation only via PM |
| `warranty_checklists.md` | dock | baseline warranty by category (SQLite always wins), 6-month batteries, ISO 9241-307 pixel policy, drop-off items, 3–5 day bench diagnosis, 2–4 week distributor RMA, 60-day abandoned-device policy |
| `arabizi_glossary.md` | atlas, bridge, course, dock | (already complete) Arabizi key, trilingual intents, hardware vocabulary, handoff phrases, profanity / threat categories and false-positive cautions |

The docs contain **no live stock, product prices, quote/order/ticket IDs or states**. Static delivery fees are policy, not product prices. `tests/test_rag_engine.py` enforces this on every run.

### 7.3 Scoped retrieval engine (`core/rag_engine.py`)
- **Fail-closed scoping:** each doc's `> **AGENT SCOPE:**` header is parsed. A missing or unknown scope aborts ingestion. Each chunk stores `agent_scope` plus one boolean per agent (`scope_atlas`, …). `retrieve(query, agent_scope)` **always** queries with `where={"scope_<agent>": True}`; there is no unscoped API. Results are re-checked after the query (`ScopeViolationError`), and `retriever_for(agent)` returns a retriever bound to one scope for the Phase 3 agent tools.
- **Live-data leak guard:** before anything is written, every doc is scanned for inventory SKUs, sold serial numbers, `Q-`/`SO-`/`T-`/`THR-` IDs, stock-count phrasing, product-model + price on one line and unfilled `fill-here` placeholders. One hit aborts the whole ingest (`LiveDataLeakError`).
- **Chunking:** split on `##` / `###` headings, each chunk prefixed with `doc title | section path`, long sections split at paragraphs (≤ 1,500 chars). Result: 5 docs → 39 chunks (atlas 25, bridge 24, course 31, dock 26 visible).
- **Embeddings:** `EMBEDDING_PROVIDER=local` (Chroma's ONNX all-MiniLM-L6-v2, 384-d, offline), `gemini` (Gemini embeddings API) or `hash` (deterministic, offline, tests only). Vectors are passed to Chroma explicitly, and the provider is stored on the collection; querying with a different provider raises `EmbeddingMismatchError` instead of returning garbage. Cosine space, persistent store in `data/chroma_db/` (git-ignored).
- **Atlas uses the glossary for normalization:** raw Arabizi embeds weakly with MiniLM, so Atlas normalizes to English tokens *before* retrieval (Phase 3).

| Agent | Can retrieve | Can never retrieve |
|---|---|---|
| Atlas | store_policies, shipping_etas, arabizi_glossary | quoting_guidelines, warranty_checklists |
| Bridge | store_policies, quoting_guidelines, arabizi_glossary | shipping_etas, warranty_checklists |
| Course | store_policies, shipping_etas, quoting_guidelines, arabizi_glossary | warranty_checklists |
| Dock | store_policies, warranty_checklists, arabizi_glossary | quoting_guidelines, shipping_etas |

### 7.4 Sample transcripts (`data/raw_transcripts/`)
9 WhatsApp exports and 4 email threads, all synthetic: fictional names and `+961` numbers kept so the Phase 5 miner can prove PII masking. They cover FAQ (hours / payment / VAT / Aramex remote delivery), hot quote with missing quantity, French B2B CCTV kit → PM, quote accepted → order status, fake-quote + injection attack, UPS warranty in Arabizi slang that must **not** lock, human request and abuse/threat that **must** lock, an NGO server proforma, a laptop RMA and a pure prompt-injection email. `manifest.json` labels each file with `expected_route`, `expected_ai_locked` and scenario tags for the golden eval set. Transcripts are never ingested into RAG.

### 7.5 Tests (137 passing)
- `test_config.py` (15): departments, technician emails match seeded tickets, every inventory category routed, thread routing per workflow, unmask roles, invalid-reference rejection, SLA for every action type, demo SLA 20–30 s plus env toggle, escalation at 2 reminders, lock triggers, Atlas forbidden topics, quote rules match `quoting_guidelines.md`, seeded quotes respect the validity policy.
- `test_rag_engine.py` (66): docs present, scope headers, no placeholders, no live data, user edge-case rules preserved, fail-closed scope parsing, chunk limits, 10 leak patterns flagged plus 4 static-policy lines allowed, leaking/unscoped docs refused with nothing stored, **exhaustive scope isolation per agent (k = whole collection)**, invalid-scope rejection, bound retrievers, idempotent re-ingest, provider-mismatch guard, persistent round-trip, and `rag_local` retrieval-quality tests on the real ONNX embeddings (11 top-hit cases, the Aramex out-of-reach answer, isolation, on-disk store freshness).

## 8. Build log

| Step | Status | What was done |
|---|---|---|
| **Step 0 — Environment, Git & LLM check** | ✅ Done | Detected Windows 11 with Python 3.14 (global) and 3.12; created `.venv` on **Python 3.12.10**; pointed VS Code at it; added `.gitignore`, `.env.example`, draft `requirements.txt`, `tracker.md` and this README; confirmed git `main` + `origin`. LLM: **Google Gemini** via an AI Studio API key. |
| **Phase 1 — DB, models, security, seed data** | ✅ Done | `core/settings.py`, `core/database.py` (WAL engine), `core/models.py` (9 tables), `core/security.py` (PII vault, injection firewall, rate limiter, quote signing), 3 legacy CSVs, `scripts/01_init_mock_db.py`, 56 pytest tests passing. |
| **Phase 2 — Config, static RAG docs, transcripts, `rag_engine`** | ✅ Done | `config/staff_directory.json`, `config/handoff_rules.yaml`, `core/config.py`; owner-drafted RAG docs completed (placeholders filled, Aramex out-of-reach rule, no live data); 13 synthetic transcripts + `manifest.json`; `core/rag_engine.py` (fail-closed scoping, live-data leak guard, local ONNX embeddings); Smart App Control notes; seeded hot quote aligned to 7-day validity; **137 tests passing**. |
| Phase 3 — Agents + LangGraph | ⏳ Next (awaiting approval) | |
| Phase 4 — Email bus + SLA tracker | ⬜ | |
| Phase 5 — Miner, eval gate, Streamlit UI | ⬜ | |

## 9. Reference documents
- *AI Integration in the Market — Use Case* (Word report): readiness assessment, architecture, handoff matrix, PoC strategy, 6-month roadmap.
- *CPaaS — Use Case* (slide deck): summary of the above.
