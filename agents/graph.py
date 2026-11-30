"""LangGraph workflow + runtime facade.

    START -> atlas -+-> bridge ------------------+-> finalize -> END
                    +-> course -+-> (bridge) ----+
                    +-> dock ---------------------+
                    +-> finalize (FAQ / greeting / locked)

* Checkpointer: ``SqliteSaver`` on ``CHECKPOINT_DB`` (thread_id = session_id) so
  slot-filling, locks and history survive restarts; ``InMemorySaver`` in tests.
* Only masked + sanitized text enters the graph state (Atlas.preprocess runs
  first), so checkpoints never contain raw PII.

``GcsAssistant.handle(InboundMessage) -> AgentReply`` is what channel adapters
(CLI now, Streamlit/WhatsApp/Gmail later) call.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Callable, Optional

from langgraph.graph import END, START, StateGraph

from agents.atlas import Atlas
from agents.bridge import Bridge
from agents.course import Course
from agents.deps import AgentDeps
from agents.dock import Dock
from agents.i18n import t
from agents.llm import get_llm
from agents.schemas import AgentReply, GraphState, InboundMessage, Language, Route
from agents.tools import AgentDB
from core.config import load_handoff_rules, load_staff_directory
from core.database import create_db_engine, init_db
from core.email_bus import EmailBus, PersistentEmailBus
from core.models import ClientSession, utcnow
from core.rag_engine import StaticRAG, get_rag
from core.security import PIIMasker, PIIVault, SlidingWindowRateLimiter
from core.settings import PROJECT_ROOT, get_env


def _finalize(deps: AgentDeps):
    db = AgentDB(deps.engine, "atlas")

    def node(state: dict[str, Any]) -> dict[str, Any]:
        history = list(state.get("history") or [])
        history.append({"role": "client", "text": state.get("turn_text", "")[:500]})
        if state.get("reply"):
            history.append({"role": "assistant", "agent": state.get("route", ""), "text": state["reply"][:500]})
        with db.session() as gs:
            sess = gs.get(ClientSession, state["session_id"])
            if sess is not None and not sess.ai_locked and state.get("active_agent"):
                sess.active_agent = state["active_agent"]
                sess.updated_at = utcnow()
        return {"history": history[-deps.history_turns * 2:]}

    return node


def build_graph(deps: AgentDeps, checkpointer=None):
    atlas, bridge, course, dock = Atlas(deps), Bridge(deps), Course(deps), Dock(deps)
    g = StateGraph(GraphState)
    g.add_node("atlas", atlas)
    g.add_node("bridge", bridge)
    g.add_node("course", course)
    g.add_node("dock", dock)
    g.add_node("finalize", _finalize(deps))

    g.add_edge(START, "atlas")
    g.add_conditional_edges(
        "atlas",
        lambda s: s.get("route") if s.get("route") in ("bridge", "course", "dock") else "finalize",
        {"bridge": "bridge", "course": "course", "dock": "dock", "finalize": "finalize"},
    )
    g.add_conditional_edges("course", lambda s: "bridge" if s.get("handoff_to") == "bridge" else "finalize",
                            {"bridge": "bridge", "finalize": "finalize"})
    g.add_edge("bridge", "finalize")
    g.add_edge("dock", "finalize")
    g.add_edge("finalize", END)
    return g.compile(checkpointer=checkpointer), atlas


def sqlite_checkpointer(path: Optional[str] = None):
    from langgraph.checkpoint.sqlite import SqliteSaver

    p = Path(path or get_env("CHECKPOINT_DB", "./data/langgraph_checkpoints.db"))
    p = p if p.is_absolute() else (PROJECT_ROOT / p).resolve()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return SqliteSaver(conn)


class GcsAssistant:
    """Runtime facade: preprocess (security) -> graph -> AgentReply."""

    def __init__(self, deps: AgentDeps, checkpointer=None):
        if checkpointer is None:
            from langgraph.checkpoint.memory import InMemorySaver

            checkpointer = InMemorySaver()
        self.deps = deps
        self.checkpointer = checkpointer
        self.graph, self.atlas = build_graph(deps, checkpointer)

    @classmethod
    def from_env(cls, *, db_url: Optional[str] = None, rag: Optional[StaticRAG] = None,
                 bus: Optional[EmailBus] = None, checkpoint_db: Optional[str] = None,
                 llm_mode: Optional[str] = None) -> "GcsAssistant":
        engine = init_db(create_db_engine(db_url))  # idempotent: adds Phase-4 tables to an existing DB
        vault = PIIVault(engine)
        deps = AgentDeps(
            engine=engine, llm=get_llm(llm_mode), rag=rag or get_rag(), bus=bus or PersistentEmailBus(engine),
            staff=load_staff_directory(), rules=load_handoff_rules(), vault=vault, masker=PIIMasker(vault),
            limiter=SlidingWindowRateLimiter.from_env(),
        )
        return cls(deps, sqlite_checkpointer(checkpoint_db))

    def post_agent_message(self, session_id: str, agent: str, text: Optional[str],
                           updater: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None) -> bool:
        """Append an asynchronous agent message (staff-reply wake-up) to the client's LangGraph thread.

        Keeps the conversation memory consistent: e.g. after a Pricing-Manager quote, "confirm" in the
        chat resolves ``last_quote_id``. Returns False when the session has no checkpoint yet.
        """
        config = {"configurable": {"thread_id": session_id}}
        snap = self.graph.get_state(config)
        values = dict(snap.values) if snap and snap.values else {}
        if not values:
            return False
        update: dict[str, Any] = dict(updater(values) if updater else {})
        if text:
            history = list(values.get("history") or [])
            history.append({"role": "assistant", "agent": agent, "text": text[:500]})
            update["history"] = history[-self.deps.history_turns * 2:]
        if update:
            self.graph.update_state(config, update, as_node="finalize")
        return True

    def state(self, session_id: str) -> dict[str, Any]:
        snap = self.graph.get_state({"configurable": {"thread_id": session_id}})
        return dict(snap.values) if snap else {}

    def handle(self, msg: InboundMessage) -> AgentReply:
        pre = self.atlas.preprocess(msg)
        session_id = msg.session_id or f"{msg.channel.value.lower()}-{pre.client_hash.lower()}"
        llm = self.deps.llm
        if hasattr(llm, "begin_turn"):
            llm.begin_turn()
        if pre.throttled:
            return AgentReply(session_id=session_id, client_hash=pre.client_hash, route=Route.THROTTLED, agent="atlas",
                              text=t("throttled", pre.language_hint), language=pre.language_hint,
                              actions=["rate_limited"], llm_backend=llm.name, llm_fallback_active=llm.fallback_active)
        result = self.graph.invoke(
            {
                "session_id": session_id,
                "client_hash": pre.client_hash,
                "channel": msg.channel.value,
                "turn_text": pre.masked_text,
                "injection_flagged": pre.sanitization.is_injection,
                "injection_rules": pre.sanitization.matched_rules,
            },
            config={"configurable": {"thread_id": session_id}},
        )
        route = Route(result.get("route", Route.ATLAS.value))
        return AgentReply(
            session_id=session_id,
            client_hash=pre.client_hash,
            route=route,
            agent=route.value if route not in (Route.LOCKED_HUMAN, Route.THROTTLED) else "atlas",
            text=result.get("reply", ""),
            language=Language(result.get("language") or pre.language_hint.value),
            ai_locked=bool(result.get("ai_locked")),
            actions=list(result.get("actions") or []),
            triage=result.get("triage"),
            injection_flagged=pre.sanitization.is_injection,
            llm_backend=llm.name,
            llm_fallback_active=llm.fallback_active,
            **_llm_provenance(llm),
        )


def _llm_provenance(llm: Any) -> dict[str, Any]:
    """Which model really served each LLM call of this turn (honest reporting for CLI / Streamlit)."""
    trace = llm.turn_trace() if hasattr(llm, "turn_trace") else []
    return {"llm_calls": [f"{c.task}={c.label()}" for c in trace],
            "llm_degraded": any(c.degraded for c in trace)}
