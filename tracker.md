# tracker.md — Session Checkpoint & Granular Task Log

> Read this file FIRST at the start of every session or after any interruption.
> Statuses: `TODO` · `IN_PROGRESS` · `DONE` · `BLOCKED`

## Current Position
- **Phase:** Phase 2 — Config, static RAG docs, transcripts, rag_engine
- **State:** Phase 2 complete (**137/137 tests pass** via `python -m pytest`, real DB re-seeded, `data/chroma_db` built), committed & pushed — **awaiting user approval for Phase 3**
- **Exact next task:** Phase 3.1 — `agents/schemas.py` (Pydantic v2 contracts + LangGraph state). Use `core.config.staff_directory()/handoff_rules()` and `core.rag_engine.get_rag().retriever_for(<agent>)`.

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

## Phase 3 — Agents + LangGraph
| # | Task | Status |
|---|---|---|
| 3.1 | `agents/schemas.py` | TODO |
| 3.2 | `agents/atlas.py` | TODO |
| 3.3 | `agents/bridge.py` | TODO |
| 3.4 | `agents/course.py` | TODO |
| 3.5 | `agents/dock.py` | TODO |
| 3.6 | `graph.py` + SqliteSaver | TODO |
| 3.6b | LLM factory: `LLM_MODE=gemini|mock`, auto-fallback to mock on HTTP 429/quota (`LLM_AUTO_FALLBACK_ON_429`) | TODO |
| 3.7 | CLI conversation tests | TODO |
| 3.8 | README/tracker, commit, push | TODO |

## Phase 4 — Email bus + SLA tracker
| # | Task | Status |
|---|---|---|
| 4.1 | `core/email_bus.py` | TODO |
| 4.2 | `core/state_tracker.py` + APScheduler | TODO |
| 4.3 | Async wake-up tests (fast SLA) | TODO |
| 4.4 | README/tracker, commit, push | TODO |

## Phase 5 — Miner, eval gate, Streamlit UI
| # | Task | Status |
|---|---|---|
| 5.1 | `scripts/02_transcript_miner.py` | TODO |
| 5.2 | `eval_runner.py` (95% gate) | TODO |
| 5.3 | `app.py` dual-inbox simulator (+ 1-click Gemini/Mock toggle, 429 banner) | TODO |
| 5.4 | Final README/tracker, commit, push | TODO |

---

## Open Issues / Decisions
1. ~~LLM access~~ — RESOLVED: Gemini API key in `.env`; `GEMINI_MODEL=gemini-3.8-flash`, `GEMINI_FAST_MODEL=gemini-3.5-flash-lite`.
2. ~~Embeddings~~ — APPROVED: `EMBEDDING_PROVIDER=local` (Chroma ONNX MiniLM).
3. ~~Mock LLM~~ — APPROVED: `LLM_MODE=mock` for tests + **auto-fallback on 429** and a **1-click toggle** in Streamlit/eval (tasks 3.6b, 5.3).
4. ~~Email~~ — APPROVED: simulated email bus behind a swap-ready adapter interface (Gmail later).
5. **User action (non-blocking):** `.env` still has the placeholder `PII_HASH_SALT` (code warns). Set a long random value, then re-run `scripts/01_init_mock_db.py --reset` (tokens change with the salt). Optionally add `QUOTE_SIGNING_KEY` and `LLM_AUTO_FALLBACK_ON_429=true` to `.env` (code defaults already cover them).
6. ~~Windows Smart App Control / SQLAlchemy `_util_cy`~~ — RESOLVED permanently by user: SQLAlchemy reinstalled pure-Python (`DISABLE_SQLALCHEMY_CEXT=1`, `--no-binary sqlalchemy`). **Rule:** never call `.venv\Scripts\*.exe` launchers; always `python -m <tool>`. Watch for new unsigned .pyd/.dll when adding deps (Phase 3: langgraph-checkpoint-sqlite; Phase 5: streamlit — run via `python -m streamlit run app.py`).
7. Re-running the seed without `--reset` upserts seeded rows (quote `valid_until` dates are refreshed relative to now) — don't re-seed mid-demo.
8. **RAG + raw Arabizi:** MiniLM embeds raw Arabizi weakly (d≈0.73 vs ≈0.45–0.6 for English). Phase 3 Atlas must normalize to English tokens *before* calling `retrieve()`.
9. **Business phone in RAG:** `store_policies.md` holds the real GCS hotline `+961 76 642 942` and `@gcscomputerpro.com` emails (user-provided). The PII masker would tokenize them if Atlas re-masked its own output — Phase 3: mask only inbound client text, or allowlist company contact details.
10. **Transcript miner (Phase 5):** masker leaves a bare first-name sign-off (e.g. "Tarek") unmasked — pass the email `From:` display name / WhatsApp profile name as `known_names`. Also implement fallback sample generation if `data/raw_transcripts/` is empty.
11. If `EMBEDDING_PROVIDER` changes, rebuild: `python -m core.rag_engine --reset` (mismatch raises `EmbeddingMismatchError`).

## Commit Log
| Commit | Phase | Summary |
|---|---|---|
| `84d17dd` | — | first commit (pre-existing placeholder README) |
| `a2e1fe8` | 0 | chore: Step 0 environment, git hygiene, tracker & README outline |
| `3368f86` | 1 | feat(core): Phase 1 - SQLite WAL data layer, 9 models, PII/injection/rate-limit security, seed script + 56 tests |
| `b4a31d8` | 1 | docs(tracker): record Phase 1 commit hash |
| _(this commit)_ | 2 | feat(rag): Phase 2 - staff/handoff config, completed static RAG docs, transcripts, scoped ChromaDB engine + 137 tests |
