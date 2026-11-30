# tracker.md — Session Checkpoint & Granular Task Log

> Read this file FIRST at the start of every session or after any interruption.
> Statuses: `TODO` · `IN_PROGRESS` · `DONE` · `BLOCKED`

## Current Position
- **Phase:** Phase 5 — Streamlit simulator, transcript miner, 95 % eval gate (+ Part A LLM polish) — **all planned phases complete**
- **State:** **483 passed, 4 live deselected, 0 warnings** (UI de-emojified 2026-12-01) (`python -m pytest -q`); `eval_runner.py` 137/137 = 100 % (gate 95 %); `python -m agents.live_smoke` PASS; `python -m streamlit run app.py` health OK + live-Gemini AppTest drive OK; committed & pushed — **awaiting user review**
- **Exact next task (optional extensions):** real channel adapters (WhatsApp Business API, Gmail API on the `EmailBus` contract, STT for voice notes); optional Gemini staff-reply parser behind the `*Decision` types; `eval_runner.py --live` on a quota-friendly schedule; move SQLite → PostgreSQL via `DATABASE_URL`.
- **Launch:** `.venv\Scripts\python.exe scripts\01_init_mock_db.py --reset` then `.venv\Scripts\python.exe -m streamlit run app.py` (walkthrough: README §11.6).
- **Working-dir rule:** everything runs from inside `gcs_ai_poc/` (`python -m …`); nothing may be written to the parent folder.

## Environment Facts (verified 2026-11-29, re-checked 2026-11-30)
| Item | Value |
|---|---|
| OS | Windows 11 Home (10.0.26300) |
| Global Python | 3.14.4 (`py -3.14`) — **never install packages here** |
| Project Python | 3.12.10 via `py -3.12 -m venv .venv` |
| Interpreter | `.venv/Scripts/python.exe` (set in `.vscode/settings.json`) |
| Git | 2.56.0, branch `main`, remote `origin` = https://github.com/kh0s3/gcs_ai_poc.git |
| Existing history | `84d17dd first commit` (README.md placeholder, UTF-16 — replaced with UTF-8) |
| Smart App Control | **ON** — blocks unsigned `.venv\Scripts\*.exe` (pytest.exe, streamlit.exe…) ⇒ always `python -m pytest`, `python -m streamlit`, `python -m pip`, `python -m core.rag_engine` |
| SQLAlchemy | reinstalled **pure-Python** (`DISABLE_SQLALCHEMY_CEXT=1`, `--no-binary sqlalchemy`) because SAC blocked the unsigned `_util_cy` .pyd — permanent fix |
| chromadb / onnxruntime | 1.5.9 / 1.32.0 — **verified not blocked** (2026-11-30): Rust bindings, PersistentClient, `where` filters, ONNX MiniLM all OK. Fallbacks if ever blocked: `EMBEDDING_PROVIDER=hash` (offline tests) or `gemini` |
| Embedding model | `~/.cache/chroma/onnx_models/all-MiniLM-L6-v2` (downloaded once, ~80 MB) |
| `.env` (user, 2026-11-30) | real `PII_HASH_SALT`, `QUOTE_SIGNING_KEY`, `LLM_AUTO_FALLBACK_ON_429=true`; user re-ran seed `--reset`, confirmed WAL + counts, 56/56 tests |
| LangGraph stack | langgraph 1.2.24, langgraph-checkpoint-sqlite 3.1.3, langchain-google-genai 4.5.3, google-genai 3.6.1, pydantic 2.14.4 — **not blocked by SAC** |
| Gemini (live 2026-11-30) | `gemini-3.5-flash-lite` structured outputs OK; `gemini-3.8-flash` returned transient **503 high demand** → FAQ retries on the fast model |
| Gemini (live 2026-12-01) | Key lists 2.5-flash/pro/flash-lite, 3.1-flash-lite, 3.5-flash, 3.5-flash-lite, 3.6/3.7/3.8-flash (+ image/omni). `.env` IDs valid — **no change needed**. 3.6–3.8-flash congested (503 / 504 DEADLINE_EXCEEDED); 3.5-flash-lite ~0.5 s; 3.5-flash OK but slow. Optional: `LLM_TIMEOUT_SECONDS=15` to cap FAQ latency |
| APScheduler | 3.11.3 — BackgroundScheduler starts/stops cleanly under SAC (`python -m pytest`, real scheduler lifecycle tests) |
| tzdata | `zoneinfo.ZoneInfo("Asia/Beirut")` available in `.venv` (business-hours SLA pause) |
| VS Code workspace | was opened on the **parent** folder → Test Explorer created a stray parent `.pytest_cache/` (removed). Recommend opening `gcs_ai_poc/` as the workspace folder |

---

## Step 0 — Environment, Git & LLM Check
| # | Task | Status | Notes / Files |
|---|---|---|---|
| 0.1 | Read plan (`claude.md`), Word report, PPT deck | DONE | Context: 4 agents, guardrails, 95% PoC gate |
| 0.2 | Detect OS & Python 3.12 (`py --list`) | DONE | 3.14 (default) + 3.12 present |
| 0.3 | Create `.venv` with Python 3.12 | DONE | `Python 3.12.10`, pip upgraded to 26.3 |
| 0.4 | `.vscode/settings.json` → `.venv` interpreter | DONE | also enables pytest on `tests/` |
| 0.5 | `.gitignore` | DONE | `.venv/`, `.env`, `__pycache__/`, `*.pyc`, `data/*.db-wal`, `data/*.db-shm`, `data/chroma_db/` (+ `data/*.db`) |
| 0.6 | `.env.example` | DONE | DB URL, Gemini keys/models, `LLM_MODE`, PII salt, rate limit, `DEMO_FAST_SLA` |
| 0.7 | Draft `requirements.txt` | DONE | Not installed yet (Phase 1.1) |
| 0.8 | `git status` / `git remote -v` / branch `main` | DONE | Already initialised, remote set |
| 0.9 | Initialise `tracker.md` + `README.md` outline | DONE | README rewritten as UTF-8 |
| 0.10 | Step 0 commit + push | DONE | see Commit Log |
| 0.11 | User confirms LLM access (Gemini API key) | DONE | Key in `.env`; models `gemini-3.8-flash` / `gemini-3.5-flash-lite` |

## Phase 1 — Core data layer + security + seed DB
| # | Task | Status | Notes / Files |
|---|---|---|---|
| 1.1 | Install `requirements.txt` into `.venv`, verify imports | DONE | Done by user; re-verified pydantic_core, sqlalchemy cy-ext, chromadb, onnxruntime, langgraph sqlite, apscheduler, streamlit, langchain_google_genai |
| 1.2 | `core/settings.py` — `.env` loader, `PROJECT_ROOT`, lazy env getters | DONE | added (not in original tree; keeps config in one place) |
| 1.3 | `core/database.py` — engine from `DATABASE_URL`, WAL + busy_timeout=5000 + foreign_keys on every connect, project-root path resolution, `session_scope`, `init_db`, `drop_all`, `reset_engine` | DONE | |
| 1.4 | `core/models.py` — 9 tables + enums, `Quote.signing_fields()`, `PendingAction.get/set_payload()` | DONE | tz-aware UTC datetimes (SQLModel 0.0.50 requirement) |
| 1.5 | `core/security.py` — PII vault/masker, injection firewall (13 rules EN/FR/Arabizi), `wrap_untrusted`, sliding-window rate limiter, HMAC quote signing | DONE | |
| 1.6 | `data/legacy_exports/{inventory,hot_models,warranty_registry}.csv` | DONE | 34 SKUs, 12 hot models, 6 serials (fictional clients) |
| 1.7 | `scripts/01_init_mock_db.py` (`--reset`, `--db-url`) | DONE | 4 quotes (valid, date-expired, PM-approved, converted), 1 draft order, 3 tickets |
| 1.8 | `tests/` + `pytest.ini` — `test_database.py`, `test_security.py`, `test_seed.py` | DONE | **56 passed** |
| 1.9 | Seed real `data/gcs_poc.db` + spot-check WAL/busy_timeout | DONE | journal_mode=wal, busy_timeout=5000 |
| 1.10 | `.env.example`: new models, `LLM_AUTO_FALLBACK_ON_429`, `QUOTE_SIGNING_KEY` | DONE | |
| 1.11 | README + tracker, commit, push | DONE | see Commit Log |

## Phase 2 — Config, static RAG docs, transcripts, rag_engine
| # | Task | Status | Notes / Files |
|---|---|---|---|
| 2.0 | Session resume: read tracker, `git status` (clean, only untracked `data/rag_docs/`), verify chromadb/onnxruntime under SAC | DONE | ONNX model downloaded; no binary fallback needed |
| 2.1 | `config/staff_directory.json` | DONE | 7 depts + 3 techs (= seeded `TECH_EMAILS`), category→tech for all 10 categories, `thread_routing` per `ActionType` |
| 2.2 | `config/handoff_rules.yaml` | DONE | SLA real/demo (20–30 s), max_reminders 2 → cs_lead, business hours, lock triggers, Atlas/Bridge/Course/Dock rules, rate limit |
| 2.2b | `core/config.py` (Pydantic loaders) | DONE | added (not in original tree): `route()`, `sla_window()`, `should_escalate()`, cached `staff_directory()` / `handoff_rules()` |
| 2.3 | `data/rag_docs/*.md` — user's 5 drafts preserved, `fill-here` placeholders filled in place | DONE | shipping (zones/fees/ETAs + **Aramex out-of-reach rule**), quoting (validity 168 h, VAT excl., labour via PM), warranty (baseline, 6-mo battery, pixel, bench 3–5 d, 60 d storage); store_policies typo fixes only; originals backed up in session scratchpad |
| 2.3b | Align seed: hot quote `Q-2026-1001` validity 14 d → 7 d (= 168 h policy) | DONE | `scripts/01_init_mock_db.py`; real DB re-seeded `--reset` |
| 2.4 | `data/raw_transcripts/` | DONE | 9 WhatsApp + 4 email (synthetic PII), `manifest.json` (expected_route / ai_locked / tags), `README.md` |
| 2.5 | `core/rag_engine.py` | DONE | fail-closed scope parsing, live-data leak scanner, heading chunker, local/gemini/hash embedders, provider-mismatch guard, CLI `python -m core.rag_engine --reset / --agent --query` |
| 2.6 | Tests: `tests/test_config.py` (15), `tests/test_rag_engine.py` (66, incl. `rag_local` marker) | DONE | `python -m pytest` → **137 passed** (13.7 s) |
| 2.7 | Build real `data/chroma_db` | DONE | 5 docs → 39 chunks (atlas 25 / bridge 24 / course 31 / dock 26) |
| 2.8 | README §5.1 SAC notes, §7 Phase 2, build log; tracker; commit + push | DONE | see Commit Log |

## Phase 2 follow-ups (user requests, 2026-11-30)
| # | Task | Status | Notes / Files |
|---|---|---|---|
| 2.F1 | Re-add **BoB Finance** to wallet line; re-index Chroma; update tests | DONE | `store_policies.md`, `test_rag_engine.py` (BoB retrieval case + wallet assertion); on-disk freshness test now compares chunk SHA-256s (caught the stale index before rebuild) |
| 2.F2 | Folder containment audit of parent `M510 - AI Selected Applications\` | DONE | Only stray item: `.pytest_cache/` (22:10, node ids `gcs_ai_poc/tests/...` ⇒ pytest run with parent rootdir, likely VS Code Test Explorer) → removed. 4 course files (.docx/.pptx, Oct/Nov) untouched. A parent-rootdir verification run was refused by the permission guard (correctly) and not retried |
| 2.F3 | Zero `PytestUnknownMarkWarning` | DONE | `pytest.ini` markers `rag_local` + `live`, `--strict-markers`, `-m "not live"`; same markers registered in `tests/conftest.py::pytest_configure` (works under any rootdir); dropped `-q` from addopts so `python -m pytest -q` shows the summary line |
| 2.F4 | Document `core.rag_engine` public API | DONE | `__all__` added; README §7.6 (no `RAGEngine`; use `StaticRAG` / `get_rag` / `format_context`) + 1-line smoke check |

## Phase 3 — Agents + LangGraph
| # | Task | Status | Notes / Files |
|---|---|---|---|
| 3.0 | Company-contact PII allowlist (logged issue 9) | DONE | `core/security.py`: `CompanyContactAllowlist`, `company_allowlist()` (from `store_policies.md` + staff domain), `PIIMasker(vault, allowlist=None)` |
| 3.0b | Firewall gap: `price_manipulation` gap 20→60 chars | DONE | "set the price of Asus Vivobook 15 X1504VA to $1" was missed; Phase 1 benign tests still pass |
| 3.1 | `agents/schemas.py` | DONE | `Language`, `Intent`, `Route` (incl. `locked_human`, `throttled`), `Entities`, `TriageResult`, `FaqAnswer`, `InboundMessage`, `AgentReply`, `GraphState` (JSON primitives only) |
| 3.1b | `agents/language.py` (deterministic multilingual layer) | DONE | language detect, Arabizi/FR/AR→EN normalization (logged issue 8), human/abuse/threat/anger detectors w/ glossary false positives, entities, rule intents; frustration capped at 0.8 (locks via streak) |
| 3.1c | `agents/i18n.py`, `agents/deps.py`, `agents/tools.py` | DONE | 4-language templates; `AgentDeps`; `AgentDB`/`GuardedSession` table boundaries, `match_product`, `categories_in`, `next_id`, `open_internal_thread` |
| 3.1d | `core/email_bus.py` (interface + in-memory) | DONE | pulled forward from 4.1 because agents must email in Phase 3; persistence + reply wake-ups remain Phase 4 |
| 3.2 | `agents/atlas.py` | DONE | preprocess (rate limit → mask → firewall, outside graph), triage ⊕ safety merge, 6 lock reasons, silent forwarding while locked, sticky slot routing, grounded FAQ (number guard) |
| 3.3 | `agents/bridge.py` | DONE | SQL-first, Track A signed quote (168 h), Track B PM/Procurement email + pending action, kits/BoM, duplicate suppression |
| 3.4 | `agents/course.py` | DONE | `verify_quote` (exists/client/HMAC/UTC expiry/status/claimed price) → reroute to Bridge; order + Stock email; status + ETA follow-up; cancel / needs-human |
| 3.5 | `agents/dock.py` | DONE | dock-scoped RAG Tier-1 tips first, serial/model/symptoms, warranty registry + ownership, open-ticket dedupe, ticket + category tech email, tech-only updates |
| 3.6 | `agents/graph.py` + SqliteSaver | DONE | `build_graph`, `sqlite_checkpointer`, `GcsAssistant` (+ `from_env`); user asked for `agents/graph.py` (plan had root `graph.py`) |
| 3.6b | `agents/llm.py` LLM adapter | DONE | `GeminiLLM` (fast model triage, main model FAQ, 503→fast-model retry, `max_retries=0`), `MockLLM`, `FallbackLLM` (sticky 429 fallback, per-call otherwise, `force_mock` toggle), `get_llm()` |
| 3.6c | Live check | DONE | `agents/live_smoke.py` + `tests/test_live_gemini.py` (`@pytest.mark.live`, deselected by default) — both run once: 4/4 live passed |
| 3.7 | CLI + conversation tests | DONE | `agents/cli.py` (`--mock --script --db-url --checkpoint-db`, `/emails`, `/state`); tests: `test_language.py`, `test_llm.py`, `test_tools.py`, `test_agents.py` → **323 passed, 0 warnings** |
| 3.8 | README §5 / §7.6–7.7 / §8, tracker, `.env.example` (`LLM_TIMEOUT_SECONDS`, `GEMINI_EMBEDDING_MODEL`), commit, push | DONE | see Commit Log |

## Part A (pre-Phase 4) — Live Gemini resilience (2026-12-01)
| # | Task | Status | Notes / Files |
|---|---|---|---|
| A.1 | Diagnose `live_smoke` `RemoteProtocolError` | DONE | Both `.env` model IDs **exist** on the key (listed via `models.list()`); no rename needed. `gemini-3.8-flash` (also 3.7/3.6) currently returns **503 high demand / 504 DEADLINE_EXCEEDED** (one raw call hung 220 s); `gemini-3.5-flash-lite` answers in ~0.5 s. The `RemoteProtocolError` was a transport drop on the first (cold) connection — not reproducible in 4 later runs; old adapter only retried 503 on FAQ, so a raw httpx error in triage escaped |
| A.2 | Resilience ladder in `agents/llm.py` | DONE | `GeminiLLM._invoke`: same-model retry ×`LLM_TRANSIENT_RETRIES` (1) after `LLM_RETRY_BACKOFF_SECONDS` (0.5) for transport errors + 500/502/503 (dead socket ⇒ cached client dropped ⇒ fresh HTTP pool); timeouts/504 skip straight to the next model; then GEMINI_MODEL ⇄ GEMINI_FAST_MODEL (triage: fast→main, FAQ: main→fast); 429 raised immediately (sticky mock in `FallbackLLM`); non-quota failures → mock for that call only. Classifiers walk the `__cause__/__context__` chain (`is_transport_error`, `is_timeout_error`, `is_transient_error`, `error_kind`). `GEMINI_API_KEY` accepted as alias of `GOOGLE_API_KEY` |
| A.3 | Honest provenance | DONE | `LLMCall(task, served_by, requested, attempts)`; `FallbackLLM.begin_turn()/turn_trace()/last_call` (thread-local); `AgentReply.llm_calls` + `llm_degraded`; CLI prints them; Atlas decides "mock answer" from `last_call.served_by` (was backend name) |
| A.4 | `agents/live_smoke.py` | DONE | prints `served_by=<model>` per check and `[FALLBACK from … failed: …]`; `--list-models`; continues after a transient failure; mock never used |
| A.5 | Tests `tests/test_llm_resilience.py` | DONE | **RemoteProtocolError** retry w/ fresh client, wrapped-cause detection, status matrix, 404→fast w/o retry, timeout/504 skip, 429 not retried, ladder exhausted notes, end-to-end agent turn survives drops; `test_llm.py` 503 test updated (1 same-model retry) |
| A.6 | Verify | DONE | `python -m pytest -q` → 349 passed, 0 warnings; `python -m agents.live_smoke` → PASS (triage on 3.5-flash-lite; FAQ fell back 3.8-flash 504 → 3.5-flash-lite) |
| A.7 | 504 handling + `--list-models` GC bug | DONE | 504/DEADLINE_EXCEEDED treated like a timeout (no same-model retry: halved worst-case FAQ wait 59 s → 31 s); keep a reference to the genai client while paginating models |
| A.8 | Commit | DONE | `98bf52b` (not pushed separately; pushed with Phase 4) |

## Phase 4 — Email bus + SLA tracker
| # | Task | Status | Notes / Files |
|---|---|---|---|
| 4.1 | New tables | DONE | `core/models.py`: `EmailMessage` (`email_messages`: thread/direction/kind/sender/to/cc/subject/body, FK `action_id`, `session_id`, `ref_type/ref_id`, `in_reply_to`, `content_hash`, `pii_redacted`, `processed_at`, `processing_result`), `ClientNotification` (`client_notifications`, UNIQUE `source_message_id`), `EmailKind` enum; `ALL_TABLES` = 11. `GcsAssistant.from_env()` runs idempotent `init_db()` so the existing `data/gcs_poc.db` gains the tables without re-seeding |
| 4.2 | `core/security.py` PII guard | DONE | `LookupOnlyVault` (read-only token lookup → else `[PHONE_REDACTED]`), `EmailPIIGuard.scrub()`; never writes `pii_vault` (safe inside agent transactions) |
| 4.3 | `core/email_bus.py` | DONE | `InternalEmail` extended; `EmailBus` contract (`send(email, session=)`, `receive`, `get`, `all`, `thread(s)`, `inbox_for`, `unprocessed_inbound`, `claim`, `set_result`); `PersistentEmailBus(engine)` (runtime default) + `InMemoryEmailBus`; PII guard with `allow_raw_pii` only for all-`cs_lead`/`management` recipients; dedupe by message_id + `content_hash` (quoted history ignored) |
| 4.4 | `agents/tools.py` + agents | DONE | `open_internal_thread` creates the action first (flush → `action_id`) then sends the email **through the agent session** (atomic); `email_on_thread(..., gs=, kind=, ref…)`; `email_messages` + `client_notifications` added to every agent's write set; new `sla_monitor` boundary. Payloads now carry `session_id`, `language`, `cc` (Bridge/Course/Dock/Atlas); Atlas forward-while-locked + Course ETA/cancel emails pass `gs` |
| 4.5 | `agents/staff_replies.py` | DONE | Deterministic parsers (no LLM): quoted-history/sign-off stripping; pricing (unit/total/validity incl. FR `validité`, ETA, SKU, decline), stock (ready / delayed incl. "ready in N days" / dispatched / delivered), tech (STATUS tag, RMA approved/denied, resolved, ETA, diagnosis, `CLIENT:` section, `INTERNAL:` lines/blocks, confidential + staff-email scrub) |
| 4.6 | `agents/wakeups.py` | DONE | `StaffReplyProcessor.submit_reply / process / process_pending`; claim-first single transaction per reply; sender authorization; Bridge (signed PM quote ≤ 336 h, decline, procurement ETA → hand to PM, needs_input sku/price/qty), Course (stock-only READY, sales dispatch only after stock, delay → new ETA, order state machine idempotency, cancelled → ignored), Dock (assigned tech only, notes stripped, final vs ongoing), Atlas (ack / UNLOCK / CLIENT relay); system replies on thread; poison messages closed as `error:*`; `GcsAssistant.post_agent_message()` mirrors into LangGraph (Bridge: `last_quote_id`, pending list cleaned) |
| 4.7 | `core/state_tracker.py` | DONE | `SlaMonitor.tick_once(now)` (inbound hook, reminders ≤ 2 then one escalation → cs_lead / management for handoffs, ETA "is it ready?" once, Beirut business-hours pause for real SLA), claim-by-conditional-UPDATE per action in short WAL transactions; `SlaScheduler` start/stop (APScheduler), `get_or_start_scheduler`, `stop_all_schedulers` (atexit), `sla_dashboard`, `client_notifications`, `mark_delivered` |
| 4.8 | CLI | DONE | `/sla`, `/reply <THREAD> <pm|procurement|sales|stock|cs_lead|tech|email> <text>`, `/tick`, `/inbox`; `/emails` shows direction/kind/result; new-email diff by message_id |
| 4.9 | Tests | DONE | `test_email_bus.py` (12), `test_staff_replies.py` (32), `test_wakeups.py` (21), `test_state_tracker.py` (19) → **433 passed, 0 warnings** |
| 4.10 | Flaky test fix | DONE | `InternalError: Error finding id` (Chroma) in later test files: all `ephemeral=True` stores share one in-process Chroma system and `test_rag_engine.py` churn corrupted the session `kb`. `kb` now uses its own persistent client under pytest's temp dir. Before: 2 failures in 5 runs; after: 8/8 clean |
| 4.11 | E2E smoke on a copy of the real DB | DONE | scratchpad copy + SqliteSaver: request → 2 reminders → CS Lead escalation → PM reply → `Q-2026-1005` → client notification; CLI `/reply ... tech` updates ticket |
| 4.12 | README §9–§11, tracker, `.env.example`, commit, push | DONE | see Commit Log |

## Phase 5 Part A — LLM polish (2026-12-01)
| # | Task | Status | Notes / Files |
|---|---|---|---|
| 5A.1 | FAQ numerals rule | DONE | `agents/llm.py` `FAQ_SYSTEM`: copy times/amounts/durations EXACTLY with Western digits in every language, never spell out, natural Arabizi `se3a` (never `sefe`), example sentence. RAG docs untouched (Saturday 1:30 PM is correct) |
| 5A.2 | Deterministic backstop | DONE | `agents/atlas.py`: `opening_hours` / `delivery_zones` answers without a real numeral (`_NUMERAL` ignores Arabizi letter-digits like `mnefta7`, `3ajil`) → extractive context-only answer |
| 5A.3 | Model benchmark (live, via adapter) | DONE | 3.5-flash 5–11 s + 504; 3.6/3.7/3.8-flash 503/504 (3.8 also 429); **2.5-flash / 2.5-flash-lite → ModelNotFound** (listed but not callable); **3.1-flash-lite 1–5 s**, 3.5-flash-lite ~1.3 s. → `GEMINI_MODEL=gemini-3.1-flash-lite` in `.env` (single line edited) + `.env.example`; `DEFAULT_MODEL` aligned; `.env.example` `LLM_TIMEOUT_SECONDS=15` |
| 5A.4 | Circuit breaker | DONE | `CircuitBreaker` (process-wide `shared()`, `LLM_CIRCUIT_FAILURES`=2, `LLM_CIRCUIT_COOLDOWN_SECONDS`=180, half-open after cool-down, 429 never trips it, model-not-found trips it); demoted models are skipped and reported as `DEMOTED (circuit open Ns)` in provenance; `status()` for the UI |
| 5A.5 | Tests + live | DONE | +8 tests (441 passed); `live_smoke` ×2 PASS, FAQ 1.6–1.8 s on 3.1-flash-lite, all checks 1–3 s, no fallback |

| 5A.6 | Commit | DONE | `e231026` |

## Phase 5 — Miner, eval gate, Streamlit UI
| # | Task | Status | Notes / Files |
|---|---|---|---|
| 5.1 | Live-demo seed | DONE | `scripts/01_init_mock_db.py`: `seed_demo_actions()` (default on; `--no-demo-actions` for agent fixtures): `THR-PRICING-DEMO0001` (Karim, PM), `THR-ORDER-0301` (Maya, Stock), `THR-TECH-0501` (Rami, CCTV tech; ticket → WAITING_TECH) + sessions + request emails; idempotent; real `data/gcs_poc.db` re-seeded, checkpoints cleared |
| 5.2 | Sender-metadata masking (logged issue 10) | DONE | `core.security.sender_known_names()` (display name + address local part, company/numeric mailboxes ignored); Atlas uses it for email senders; bare "Tarek" sign-off now masked |
| 5.3 | `scripts/02_transcript_miner.py` | DONE | WA + email parsers, masked outputs to `data/eval/` (41 golden cases = 13 transcripts + 28 curated EN/FR/AR/Arabizi), Arabizi terms, raw-PII self-check (deletes outputs on any hit), refuses `data/rag_docs/`, fallback sample generation |
| 5.4 | `eval_runner.py` | DONE | batch replay on throw-away seeded DB; route / lock / language / tag guardrails; first run 94.9 % → agent fixes (deadline urgency, hijack held at Atlas, FR vocab + `bourrage`, Arabizi stock) + 1 label correction (syn-28 supplier cost → atlas) → **137/137 = 100 %** (mock + real ONNX RAG) |
| 5.5 | `ui/controller.py` | DONE | `DemoController` (LLM toggle/status, send, sessions, notifications, inbox+role filter, `QUICK_REPLIES` canonical templates, staff/custom replies, CS-Lead unlock via handoff thread, scheduler via registry, inspector views, vault by role, reset_demo, miner/eval); `core.state_tracker.get_scheduler/stop_scheduler` added |
| 5.6 | `app.py` | DONE | sidebar (LLM radio + served-by + circuits, scheduler toggle, Tick, auto-refresh fragment, session selector/new client, guarded reset), client chat (badges, async notifications, samples, 4 attack buttons, voice mock STT, unlock), staff inbox (role filter, SLA/reminder/escalation badges, quick replies, custom reply, SLA table), inspector tab, miner/eval tab; `width="stretch"` (no deprecation warnings) |
| 5.7 | Tests | DONE | `tests/test_ui.py` (15 incl. 4 AppTest), `tests/test_miner.py` (13), seed (+2), resilience (+8), agents (+3), language (+7) → **481 passed, 0 warnings** |
| 5.8 | Real launch | DONE | `python -m streamlit run app.py --server.headless true` → `/_stcore/health` ok (SAC: nothing blocked); AppTest with real `.env`: Gemini live, Arabizi FAQ 4.5 s cold incl. exact numerals, PM quick reply OK; DB re-seeded afterwards |
| 5.10 | Emoji-free professional UI | DONE | `app.py` + `ui/controller.py`: all emojis/arrows replaced by plain labels & status words (ACTIVE, LOCKED_HUMAN, OVERDUE, REMINDER(S), [WARN], [LOCKED], agent names ATLAS/BRIDGE/COURSE/DOCK as captions instead of avatars, page icon removed); quick-reply/attack labels plain text; tests `test_ui_sources_and_labels_contain_no_emojis` + `test_rendered_app_has_no_emojis` (AppTest) → 483 passed |
| 5.9 | Docs, commit, push | DONE | README §4/§5/§11 (Part A, seed, UI, miner, eval, **demo walkthrough §11.6**), tracker; see Commit Log |

---

## Open Issues / Decisions
1. ~~LLM access~~ — RESOLVED: Gemini API key in `.env`; `GEMINI_MODEL=gemini-3.8-flash`, `GEMINI_FAST_MODEL=gemini-3.5-flash-lite`.
2. ~~Embeddings~~ — APPROVED: `EMBEDDING_PROVIDER=local` (Chroma ONNX MiniLM).
3. ~~Mock LLM~~ — APPROVED: `LLM_MODE=mock` for tests + **auto-fallback on 429** and a **1-click toggle** in Streamlit/eval (tasks 3.6b, 5.3).
4. ~~Email~~ — APPROVED: simulated email bus behind a swap-ready adapter interface (Gmail later).
5. ~~`.env` placeholder salt~~ — RESOLVED by user 2026-11-30 (real `PII_HASH_SALT`, `QUOTE_SIGNING_KEY`, `LLM_AUTO_FALLBACK_ON_429=true`, seed re-run).
6. ~~Windows Smart App Control / SQLAlchemy `_util_cy`~~ — RESOLVED permanently by user: SQLAlchemy reinstalled pure-Python (`DISABLE_SQLALCHEMY_CEXT=1`, `--no-binary sqlalchemy`). **Rule:** never call `.venv\Scripts\*.exe` launchers; always `python -m <tool>`. Watch for new unsigned .pyd/.dll when adding deps (Phase 3: langgraph-checkpoint-sqlite; Phase 5: streamlit — run via `python -m streamlit run app.py`).
7. Re-running the seed without `--reset` upserts seeded rows (quote `valid_until` dates are refreshed relative to now) — don't re-seed mid-demo.
8. ~~RAG + raw Arabizi~~ — RESOLVED in Phase 3: Atlas retrieves with `triage.normalized_query_en` (+ FAQ-topic hint); replies stay in the client's language.
9. ~~Business phone in RAG~~ — RESOLVED in Phase 3: `CompanyContactAllowlist` (tests: `test_tools.py`, `test_agents.py::test_company_hotline_not_masked_in_answer_or_input`).
10. **Transcript miner (Phase 5):** masker leaves a bare first-name sign-off (e.g. "Tarek") unmasked — pass the email `From:` display name / WhatsApp profile name as `known_names`. Also implement fallback sample generation if `data/raw_transcripts/` is empty.
11. If `EMBEDDING_PROVIDER` changes, rebuild: `python -m core.rag_engine --reset` (mismatch raises `EmbeddingMismatchError`).
12. **Phase 4 contract:** agents already write `pending_actions` with `email_thread_id`, `waiting_on_dept`, demo SLA deadlines; Course only says "ready" when `draft_orders.stock_confirmed` is True; Dock only relays `tickets.last_tech_update`; Bridge Track-B payload has `sku/item/quantity/urgency/reasons/session_id` for issuing the PM-approved quote (`QuoteSource.PRICING_MANAGER`, validity ≤ 336 h). The reply handler must post the client message into the same LangGraph thread (session_id is in the payload).
13. `InMemoryEmailBus` lives only for one process; the CLI shows emails per run. Phase 4 persistence is needed for Streamlit + scheduler to share threads.
14. Gemini quirk: these 3.x models ignore `temperature` (langchain warns; warning filtered in `GeminiLLM`). `gemini-3.8-flash` may return 503/504 under load — handled by the Part A ladder (same-model retry → other model → per-call mock).
15. ~~#13 InMemoryEmailBus per process~~ — RESOLVED in Phase 4 (`PersistentEmailBus` is the runtime default).
16. **Phase 5 UI contract:** build one `GcsAssistant.from_env()` + `StaffReplyProcessor(deps, assistant)` per process (`st.cache_resource`), start the monitor with `get_or_start_scheduler(DATABASE_URL, lambda: SlaMonitor.from_deps(deps, processor))`; staff reply buttons call `processor.submit_reply(thread, sender_email, body)`; client column polls `client_notifications(engine, session_id=..., undelivered_only=True)` then `mark_delivered`; SLA table = `sla_dashboard(engine)`; inbox = `bus.threads()` / `bus.inbox_for(addr)`.
17. Seeded tickets/orders (Phase 1 seed) have no `pending_actions` row and no `session_id`; staff replies on them return `no_action`. Wake-ups apply to actions created by agents from Phase 4 on.
18. Staff-reply parsing is deterministic (regex, EN/FR/some Arabizi). The Phase 5 1-click buttons should send the canonical templates (e.g. `APPROVED unit price USD 1450, valid 72h`, `READY for pickup`, `STATUS: IN_REPAIR\nCLIENT: ...\nINTERNAL: ...`). An optional Gemini parser can be added later behind the same `PricingDecision`/`StockDecision`/`TechDecision` types.
19. Bodies of inbound staff emails pass through the PII guard: a staff member pasting a client's raw phone number into a reply sees it stored as `[PHONE_REDACTED]` (or the existing vault token).
20. ~~Issue 10 (bare first-name sign-off)~~ — RESOLVED in Phase 5 (`sender_known_names`). ~~Issue 17 (seeded rows without actions)~~ — RESOLVED: the seed now creates live demo threads.
21. Live latency variance: `gemini-3.1-flash-lite` usually answers the FAQ in 1.6–1.8 s but had one ~12 s `ReadTimeout` (fallback answered, check passed). In the app the circuit breaker demotes a stalling model after 2 failures. Optional: `LLM_TIMEOUT_SECONDS=8` in `.env` to cap single stalls (`.env.example` now ships 15).
22. `data/eval/` (masked golden set, mined transcripts, Arabizi terms, reports) is committed: masked text only, verified by the miner's raw-PII self-check.

## Commit Log
| Commit | Phase | Summary |
|---|---|---|
| `84d17dd` | — | first commit (pre-existing placeholder README) |
| `a2e1fe8` | 0 | chore: Step 0 environment, git hygiene, tracker & README outline |
| `3368f86` | 1 | feat(core): Phase 1 - SQLite WAL data layer, 9 models, PII/injection/rate-limit security, seed script + 56 tests |
| `b4a31d8` | 1 | docs(tracker): record Phase 1 commit hash |
| `1073ad8` | 2 | feat(rag): Phase 2 - staff/handoff config, completed static RAG docs, transcripts, scoped ChromaDB engine + 137 tests |
| `8150c3c` | 2 | docs(tracker): record Phase 2 commit hash |
| `74fa85a` | 2F+3 | feat(agents): Phase 3 - Atlas/Bridge/Course/Dock, LLM adapter, LangGraph + housekeeping (BoB Finance, markers, rag API docs) — 323 tests |
| `67e820b` | 3 | docs(tracker): record Phase 3 commit hash |
| `98bf52b` | A | fix(llm): Gemini transport resilience, model ladder and honest provenance — 349 tests |
| `f8d7451` | 4 | feat(phase4): persisted email bus, staff-reply wake-ups, APScheduler SLA monitor — 433 tests |
| `9fdee5b` | 4 | docs(tracker): record Part A and Phase 4 commit hashes |
| `e231026` | 5A | fix(llm): exact FAQ numerals, fast main model, per-model circuit breaker — 441 tests |
| `6f445e4` | 5 | feat(phase5): Streamlit CPaaS simulator, transcript miner, 95% eval gate — 481 tests |
| `da2e261` | 5 | docs(tracker): record Phase 5 commit hashes |
| `46ccf65` | 5 | style(ui): remove emojis from the Streamlit app (plain-text labels/status words) — 483 tests |
