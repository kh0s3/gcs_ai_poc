"""Agent tool layer: per-agent SQLite table boundaries + shared helpers.

Every agent gets an :class:`AgentDB` bound to its name. All reads/writes go
through a :class:`GuardedSession` that inspects each statement / ORM object and
raises :class:`TableAccessError` if the table is outside that agent's allowlist
(``AGENT_TABLE_ACCESS``). Writable tables are implicitly readable.

Helpers here never return ``supplier_cost_usd`` (confidential) to an agent.
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterator, Optional

from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, select

from core.config import HandoffRules, StaffDirectory
from core.email_bus import EmailBus, InternalEmail, new_thread_id
from core.models import (
    ActionStatus,
    ActionType,
    AgentName,
    EmailKind,
    HotModel,
    PendingAction,
    ProductInventory,
    utcnow,
)

_MAIL = frozenset({"email_messages", "client_notifications"})  # internal threads + async client outbox (Phase 4)
AGENT_TABLE_ACCESS: dict[str, dict[str, frozenset[str]]] = {
    "atlas": {"read": frozenset({"sessions"}), "write": frozenset({"sessions", "pending_actions"}) | _MAIL},
    "bridge": {"read": frozenset({"products_inventory", "hot_models", "quotes"}),
               "write": frozenset({"quotes", "pending_actions"}) | _MAIL},
    "course": {"read": frozenset({"quotes", "draft_orders", "products_inventory"}),
               "write": frozenset({"quotes", "draft_orders", "pending_actions"}) | _MAIL},
    "dock": {"read": frozenset({"products_warranty", "tickets", "products_inventory"}),
             "write": frozenset({"tickets", "pending_actions"}) | _MAIL},
    # Background SLA monitor (core/state_tracker.py): only pending actions + internal email.
    "sla_monitor": {"read": frozenset(), "write": frozenset({"pending_actions", "email_messages"})},
}


class TableAccessError(PermissionError):
    pass


def _table_of(model_or_obj: Any) -> str:
    return getattr(model_or_obj, "__tablename__", None) or type(model_or_obj).__tablename__


def _statement_tables(statement: Any) -> set[str]:
    names: set[str] = set()
    for attr in ("get_final_froms", "columns_clause_froms"):
        fn = getattr(statement, attr, None)
        froms = fn() if callable(fn) else (fn or [])
        for f in froms:
            name = getattr(f, "name", None)
            if name:
                names.add(name)
    table = getattr(statement, "table", None)  # update/delete
    if table is not None and getattr(table, "name", None):
        names.add(table.name)
    return names


class GuardedSession:
    def __init__(self, session: Session, agent: str):
        self._s = session
        self.agent = agent
        access = AGENT_TABLE_ACCESS[agent]
        self.readable = access["read"] | access["write"]
        self.writable = access["write"]

    def _check(self, table: str, write: bool) -> None:
        allowed = self.writable if write else self.readable
        if table not in allowed:
            verb = "write" if write else "read"
            raise TableAccessError(f"agent {self.agent!r} may not {verb} table {table!r}")

    def get(self, model: type[SQLModel], pk: Any):
        self._check(_table_of(model), write=False)
        return self._s.get(model, pk)

    def exec(self, statement: Any):
        tables = _statement_tables(statement)
        if not tables:
            raise TableAccessError("could not determine tables for statement (refused)")
        is_write = statement.__class__.__name__ in {"Update", "Delete", "Insert"}
        for t in tables:
            self._check(t, write=is_write)
        return self._s.exec(statement)

    def add(self, obj: SQLModel) -> None:
        self._check(_table_of(obj), write=True)
        self._s.add(obj)

    def flush(self) -> None:
        self._s.flush()

    def commit(self) -> None:
        self._s.commit()


class AgentDB:
    def __init__(self, engine: Engine, agent: str):
        if agent not in AGENT_TABLE_ACCESS:
            raise ValueError(f"unknown agent {agent!r}")
        self.engine = engine
        self.agent = agent

    @contextmanager
    def session(self) -> Iterator[GuardedSession]:
        with Session(self.engine, expire_on_commit=False) as s:
            gs = GuardedSession(s, self.agent)
            try:
                yield gs
                s.commit()
            except Exception:
                s.rollback()
                raise


# --------------------------------------------------------------------------
# Time helpers
# --------------------------------------------------------------------------
def as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


# --------------------------------------------------------------------------
# Products (public view, no supplier cost)
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class ProductView:
    sku: str
    brand: str
    model: str
    category: str
    description: str
    stock_qty: int
    lead_time_days: int

    @property
    def display_name(self) -> str:
        return f"{self.brand} {self.model}"

    @classmethod
    def of(cls, p: ProductInventory) -> "ProductView":
        return cls(p.sku, p.brand, p.model, p.category, p.description, p.stock_qty, p.lead_time_days)


_CATEGORY_WORDS = {
    "Laptops": {"laptop", "laptops", "notebook", "portable"},
    "Servers": {"server", "servers", "rack"},
    "Printers": {"printer", "printers", "toner", "ink"},
    "Security": {"camera", "cameras", "cctv", "nvr", "dvr", "recorder", "ptz", "surveillance"},
    "UPS & Solar": {"ups", "inverter", "solar", "battery", "panel", "panels", "power"},
    "Networking": {"router", "switch", "wifi", "access", "point", "mesh", "poe"},
    "Cables": {"cable", "cables", "cat6", "hdmi", "fiber", "patch"},
    "Monitors": {"monitor", "monitors", "screen", "display"},
    "Projectors": {"projector", "projectors"},
    "Money Counters": {"counter", "money", "bill"},
}
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(text.lower()))


@dataclass
class ProductMatch:
    product: Optional[ProductView]
    options: list[ProductView]
    category: Optional[str]

    @property
    def resolved(self) -> bool:
        return self.product is not None


def categories_in(query: Optional[str]) -> set[str]:
    """Product categories mentioned in a request (>= 2 means a multi-item kit / BoM)."""
    q = _tokens(query or "")
    return {c for c, words in _CATEGORY_WORDS.items() if q & words}


def match_product(products: list[ProductView], query: Optional[str]) -> ProductMatch:
    """Deterministic SKU resolution: model codes weigh most, then brand/model words, then category."""
    if not query:
        return ProductMatch(None, [], None)
    q = _tokens(query)
    category = next((c for c, words in _CATEGORY_WORDS.items() if q & words), None)
    scored: list[tuple[float, ProductView]] = []
    for p in products:
        sku_toks = _tokens(p.sku.replace("-", " "))
        model_toks = _tokens(p.model)
        brand_toks = _tokens(p.brand)
        score = 0.0
        for t in q:
            if t in sku_toks or t in model_toks:
                score += 3.0 if re.search(r"\d", t) and re.search(r"[a-z]", t) else 1.5
            elif t in brand_toks:
                score += 1.0
            elif t in _tokens(p.description):
                score += 0.25
        if category and p.category == category:
            score += 0.5
        if score > 0:
            scored.append((score, p))
    scored.sort(key=lambda x: (-x[0], x[1].sku))
    if not scored:
        return ProductMatch(None, [], category)
    best_score, best = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0.0
    strong = best_score >= 3.0 and best_score >= second + 1.0
    if strong:
        return ProductMatch(best, [], best.category)
    options = [p for s, p in scored[:3] if s >= max(1.0, best_score - 2.0)]
    return ProductMatch(None, options, category or best.category)


def load_products(gs: GuardedSession) -> list[ProductView]:
    return [ProductView.of(p) for p in gs.exec(select(ProductInventory).where(ProductInventory.is_active == True))]  # noqa: E712


def hot_model_for(gs: GuardedSession, sku: str, today) -> Optional[HotModel]:
    hot = gs.get(HotModel, sku)
    return hot if hot is not None and hot.valid_until >= today else None


# --------------------------------------------------------------------------
# IDs
# --------------------------------------------------------------------------
def next_id(gs: GuardedSession, model: type[SQLModel], id_field: str, prefix: str, width: int, start: int) -> str:
    col = getattr(model, id_field)
    existing = gs.exec(select(col).where(col.like(f"{prefix}%"))).all()
    nums = [int(m.group(1)) for v in existing if (m := re.fullmatch(rf"{re.escape(prefix)}(\d+)", v))]
    return f"{prefix}{(max(nums) + 1 if nums else start):0{width}d}"


# --------------------------------------------------------------------------
# Pending actions + internal email
# --------------------------------------------------------------------------
def _ref_of(payload: dict[str, Any]) -> tuple[Optional[str], Optional[str]]:
    for key, ref_type in (("ticket_id", "ticket"), ("order_id", "order"), ("quote_id", "quote")):
        if payload.get(key):
            return ref_type, str(payload[key])
    if payload.get("sku") or payload.get("item"):
        return "quote_request", str(payload.get("sku") or payload.get("item"))[:60]
    if payload.get("session_id"):
        return "handoff", str(payload["session_id"])[:60]
    return None, None


def open_internal_thread(
    gs: GuardedSession,
    *,
    bus: EmailBus,
    staff: StaffDirectory,
    rules: HandoffRules,
    agent: AgentName,
    action_type: ActionType,
    client_hash: str,
    subject: str,
    body: str,
    payload: dict[str, Any],
    category: Optional[str] = None,
    waiting_on_dept: Optional[str] = None,
    thread_id: Optional[str] = None,
    now: Optional[datetime] = None,
    demo_fast: Optional[bool] = None,
) -> PendingAction:
    """Log a WAITING_INTERNAL pending action (SLA from handoff_rules) and send its internal email.

    Both rows are written through the agent's open session, so they commit (or roll back) together.
    """
    now = now or utcnow()
    to, cc = staff.route(action_type, category=category)
    dept = waiting_on_dept or rules.sla[action_type].waiting_on_dept
    if waiting_on_dept and waiting_on_dept in staff.departments:
        primary = staff.email_for(waiting_on_dept)
        cc = [a for a in (to + cc) if a != primary]
        to = [primary]
    thread_id = thread_id or new_thread_id(action_type.value)
    payload = {**payload, "cc": cc}
    action = PendingAction(
        client_hash=client_hash,
        active_agent=agent,
        action_type=action_type,
        waiting_on_dept=dept,
        assigned_staff_email=to[0],
        email_thread_id=thread_id,
        created_at=now,
        sla_deadline_at=now + rules.sla_window(action_type, demo_fast=demo_fast),
        status=ActionStatus.WAITING_INTERNAL,
    )
    action.set_payload(payload)
    gs.add(action)
    gs.flush()  # assigns action_id
    ref_type, ref_id = _ref_of(payload)
    bus.send(InternalEmail(thread_id=thread_id, to=to, cc=cc, subject=subject, body=body, kind=EmailKind.REQUEST,
                           action_type=action_type.value, action_id=action.action_id, client_hash=client_hash,
                           session_id=payload.get("session_id"), ref_type=ref_type, ref_id=ref_id, created_at=now),
             session=gs)
    return action


def email_on_thread(bus: EmailBus, thread_id: str, to: list[str], cc: list[str], subject: str, body: str,
                    client_hash: str, action_type: Optional[str] = None, *, gs: Optional[GuardedSession] = None,
                    kind: EmailKind = EmailKind.NOTIFICATION, action_id: Optional[int] = None,
                    session_id: Optional[str] = None, ref_type: Optional[str] = None, ref_id: Optional[str] = None,
                    in_reply_to: Optional[str] = None, now: Optional[datetime] = None) -> InternalEmail:
    """Follow-up email on an existing thread (pass ``gs`` when called inside an agent transaction)."""
    return bus.send(InternalEmail(thread_id=thread_id, to=to, cc=cc, subject=subject, body=body, kind=kind,
                                  action_type=action_type, action_id=action_id, client_hash=client_hash,
                                  session_id=session_id, ref_type=ref_type, ref_id=ref_id, in_reply_to=in_reply_to,
                                  created_at=now or utcnow()),
                    session=gs)
