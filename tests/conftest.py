"""Shared fixtures: every test gets an isolated temp SQLite DB and a fixed salt."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from core.database import create_db_engine, init_db
from core.security import PIIMasker, PIIVault

PROJECT_ROOT = Path(__file__).resolve().parent.parent

MARKERS = {
    "rag_local": "retrieval-quality tests using the real local ONNX MiniLM embeddings",
    "live": "calls the real Gemini API (needs GOOGLE_API_KEY); run with -m live",
}


def pytest_configure(config):
    # Also registered in pytest.ini; repeated here so the markers are known even when
    # pytest is launched with a different rootdir (e.g. an IDE opened on the parent folder).
    for name, doc in MARKERS.items():
        config.addinivalue_line("markers", f"{name}: {doc}")


def pytest_collection_modifyitems(config, items):
    # Belt and braces: never hit the real API unless `-m live` was explicitly requested.
    if "live" in (config.getoption("-m") or "") and "not live" not in config.getoption("-m"):
        return
    skip = pytest.mark.skip(reason="live Gemini test: run with `python -m pytest -m live`")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def _test_secrets(monkeypatch):
    monkeypatch.setenv("PII_HASH_SALT", "unit-test-salt-0123456789")
    monkeypatch.delenv("QUOTE_SIGNING_KEY", raising=False)
    monkeypatch.setenv("LLM_MODE", "mock")
    from agents.llm import CircuitBreaker

    CircuitBreaker.shared().reset()  # the per-process breaker must not leak state between tests


@pytest.fixture
def db_url(tmp_path) -> str:
    return f"sqlite:///{(tmp_path / 'test_gcs.db').as_posix()}"


@pytest.fixture
def engine(db_url):
    eng = create_db_engine(db_url)
    init_db(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def vault(engine) -> PIIVault:
    return PIIVault(engine)


@pytest.fixture
def masker(vault) -> PIIMasker:
    return PIIMasker(vault)


@pytest.fixture
def seed_module():
    path = PROJECT_ROOT / "scripts" / "01_init_mock_db.py"
    spec = importlib.util.spec_from_file_location("init_mock_db", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------
# Phase 3: agent / graph fixtures (offline: mock LLM + hashing-embedder RAG)
# --------------------------------------------------------------------------
SEED_CLIENTS = {  # fictional seeded clients (scripts/01_init_mock_db.py)
    "rami": "+961 3 456 789",    # Q-2026-1001 valid hot quote, T-2026-0501 open (no tech update)
    "nour": "+961 71 234 567",   # Q-2026-1002 expired by date (status ISSUED), T-2026-0502 in repair
    "karim": "+961 1 345 678",   # Q-2026-1003 PM-approved, T-2026-0503 resolved
    "maya": "+961 76 345 678",   # Q-2026-1004 converted -> SO-2026-0301 (sent to teams)
}
NEW_CLIENT = "+961 70 118 204"


@pytest.fixture(scope="session")
def kb(tmp_path_factory):
    """One static RAG for the whole run (offline hashing embedder).

    Uses its OWN persistent Chroma client in a session temp dir: every ``ephemeral=True`` store shares
    Chroma's single in-process system, and the create/delete churn in test_rag_engine.py intermittently
    corrupted this long-lived collection ("InternalError: Error finding id") for later test files.
    """
    import uuid

    from core.rag_engine import HashingEmbedder, StaticRAG

    rag = StaticRAG(persist_dir=tmp_path_factory.mktemp("kb_chroma"), embedder=HashingEmbedder(),
                    collection_name=f"kb-{uuid.uuid4().hex[:10]}")
    rag.ingest()
    return rag


@pytest.fixture
def seeded_db_url(db_url, seed_module) -> str:
    seed_module.main(["--db-url", db_url, "--reset", "--no-demo-actions"])
    return db_url


@pytest.fixture
def make_assistant(seeded_db_url, kb):
    """Factory: GcsAssistant over the seeded temp DB with the deterministic mock LLM."""
    from agents.deps import AgentDeps
    from agents.graph import GcsAssistant
    from agents.llm import get_llm
    from core.config import load_handoff_rules, load_staff_directory
    from core.email_bus import InMemoryEmailBus
    from core.security import SlidingWindowRateLimiter

    engines = []

    def factory(checkpointer=None, llm=None, limiter=None, bus=None):
        eng = create_db_engine(seeded_db_url)
        engines.append(eng)
        vault = PIIVault(eng)
        deps = AgentDeps(
            engine=eng, llm=llm or get_llm("mock"), rag=kb, bus=bus or InMemoryEmailBus(),
            staff=load_staff_directory(), rules=load_handoff_rules(), vault=vault, masker=PIIMasker(vault),
            limiter=limiter or SlidingWindowRateLimiter(1000, 60), demo_fast_sla=True,
        )
        return GcsAssistant(deps, checkpointer=checkpointer)

    yield factory
    for eng in engines:
        eng.dispose()


@pytest.fixture
def assistant(make_assistant):
    return make_assistant()


@pytest.fixture
def say(assistant):
    """say(text, sender=NEW_CLIENT, session=None) -> AgentReply."""
    from agents.schemas import InboundMessage

    def _say(text: str, sender: str = NEW_CLIENT, session: str | None = None, name: str | None = None, a=None):
        target = a or assistant
        return target.handle(InboundMessage(sender_id=sender, text=text, session_id=session, display_name=name))

    return _say


# --------------------------------------------------------------------------
# Phase 4: persistent email bus + staff-reply wake-ups + SLA monitor
# --------------------------------------------------------------------------
STAFF = {
    "pm": "pricing.manager@gcs-poc.example",
    "procurement": "procurement@gcs-poc.example",
    "sales": "sales@gcs-poc.example",
    "stock": "stock@gcs-poc.example",
    "cs_lead": "cs.lead@gcs-poc.example",
    "management": "management@gcs-poc.example",
    "tech_power": "tech.power@gcs-poc.example",
    "tech_cctv": "tech.cctv@gcs-poc.example",
    "tech_laptops": "tech.laptops@gcs-poc.example",
}


@pytest.fixture
def p4(seeded_db_url, kb):
    """Phase 4 runtime: GcsAssistant on a PersistentEmailBus + StaffReplyProcessor + SlaMonitor (demo SLA)."""
    from types import SimpleNamespace

    from agents.deps import AgentDeps
    from agents.graph import GcsAssistant
    from agents.llm import get_llm
    from agents.schemas import InboundMessage
    from agents.wakeups import StaffReplyProcessor
    from core.config import load_handoff_rules, load_staff_directory
    from core.email_bus import PersistentEmailBus
    from core.security import SlidingWindowRateLimiter
    from core.state_tracker import SlaMonitor

    eng = create_db_engine(seeded_db_url)
    vault = PIIVault(eng)
    bus = PersistentEmailBus(eng)
    deps = AgentDeps(
        engine=eng, llm=get_llm("mock"), rag=kb, bus=bus, staff=load_staff_directory(), rules=load_handoff_rules(),
        vault=vault, masker=PIIMasker(vault), limiter=SlidingWindowRateLimiter(1000, 60), demo_fast_sla=True,
    )
    assistant = GcsAssistant(deps)
    processor = StaffReplyProcessor(deps, assistant)
    monitor = SlaMonitor.from_deps(deps, processor)

    def say(text: str, sender: str = NEW_CLIENT, session: str | None = None, name: str | None = None):
        return assistant.handle(InboundMessage(sender_id=sender, text=text, session_id=session, display_name=name))

    def reply(thread_id: str, sender: str, body: str, **kw):
        return processor.submit_reply(thread_id, sender, body, **kw)

    yield SimpleNamespace(engine=eng, bus=bus, deps=deps, assistant=assistant, processor=processor, monitor=monitor,
                          say=say, reply=reply, url=seeded_db_url)
    eng.dispose()
