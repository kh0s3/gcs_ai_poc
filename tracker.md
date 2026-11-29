# tracker.md — Session Checkpoint & Granular Task Log

> Read this file FIRST at the start of every session or after any interruption.
> Statuses: `TODO` · `IN_PROGRESS` · `DONE` · `BLOCKED`

## Current Position
- **Phase:** Step 0 — Environment, Git & LLM Check
- **State:** Step 0 complete, **awaiting user approval + LLM credentials** before Phase 1
- **Exact next task:** Phase 1.1 — `pip install -r requirements.txt` inside `.venv`, then write `core/database.py`

## Environment Facts (verified 2026-11-29)
| Item | Value |
|---|---|
| OS | Windows 11 Home (10.0.26300) |
| Global Python | 3.14.4 (`py -3.14`) — **never install packages here** |
| Project Python | 3.12.10 via `py -3.12 -m venv .venv` |
| Interpreter | `.venv/Scripts/python.exe` (set in `.vscode/settings.json`) |
| Git | 2.56.0, branch `main`, remote `origin` = https://github.com/kh0s3/gcs_ai_poc.git |
| Existing history | `84d17dd first commit` (README.md placeholder, UTF-16 — replaced with UTF-8) |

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
| 0.11 | User confirms LLM access (Gemini API key) | BLOCKED | Waiting on user — see "Open Issues" |

## Phase 1 — Core data layer + security + seed DB
| # | Task | Status |
|---|---|---|
| 1.1 | Install `requirements.txt` into `.venv`, verify imports (chromadb, langgraph, pydantic v2) | TODO |
| 1.2 | `core/database.py` — engine from `DATABASE_URL`, WAL + busy_timeout on every connect | TODO |
| 1.3 | `core/models.py` — 9 tables (`pii_vault`, `sessions`, `products_inventory`, `hot_models`, `products_warranty`, `quotes`, `draft_orders`, `tickets`, `pending_actions`) | TODO |
| 1.4 | `core/security.py` — PII masking vault, prompt-injection sanitizer, rate limiter | TODO |
| 1.5 | `data/legacy_exports/*.csv` mock exports | TODO |
| 1.6 | `scripts/01_init_mock_db.py` — seed Lebanese catalog, hot models, quotes, tickets | TODO |
| 1.7 | `tests/` unit tests for DB pragmas, models, security | TODO |
| 1.8 | Update README + tracker, commit, push | TODO |

## Phase 2 — Config, static RAG docs, transcripts, rag_engine
| # | Task | Status |
|---|---|---|
| 2.1 | `config/staff_directory.json` | TODO |
| 2.2 | `config/handoff_rules.yaml` | TODO |
| 2.3 | `data/rag_docs/*.md` (static only) | TODO |
| 2.4 | `data/raw_transcripts/` samples | TODO |
| 2.5 | `core/rag_engine.py` + scoped retrieval tests | TODO |
| 2.6 | README/tracker, commit, push | TODO |

## Phase 3 — Agents + LangGraph
| # | Task | Status |
|---|---|---|
| 3.1 | `agents/schemas.py` | TODO |
| 3.2 | `agents/atlas.py` | TODO |
| 3.3 | `agents/bridge.py` | TODO |
| 3.4 | `agents/course.py` | TODO |
| 3.5 | `agents/dock.py` | TODO |
| 3.6 | `graph.py` + SqliteSaver | TODO |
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
| 5.3 | `app.py` dual-inbox simulator | TODO |
| 5.4 | Final README/tracker, commit, push | TODO |

---

## Open Issues / Decisions Pending
1. **LLM access (BLOCKING Phase 3, not Phase 1/2):** Gemini in Gmail / Workspace ("Gemini Pro in the staff mail") is a UI feature and does **not** expose a programmatic API. The PoC needs a **Gemini API key** from Google AI Studio (or Vertex AI). Model names are configurable via `GEMINI_MODEL` / `GEMINI_FAST_MODEL` in `.env`.
2. **Embeddings:** proposed `EMBEDDING_PROVIDER=local` (Chroma built-in ONNX) to keep RAG offline/quota-free; user to confirm.
3. **Mock LLM mode:** proposed `LLM_MODE=mock` for deterministic unit tests; user to confirm.

## Commit Log
| Commit | Phase | Summary |
|---|---|---|
| `84d17dd` | — | first commit (pre-existing placeholder README) |
| (Step 0) | 0 | chore: Step 0 environment, git hygiene, tracker & README outline |
