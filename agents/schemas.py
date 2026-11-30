"""Pydantic v2 contracts shared by the agents + the LangGraph state.

* ``TriageResult`` / ``FaqAnswer`` are the LLM structured outputs (Gemini fills
  them via ``with_structured_output``; the mock LLM builds them deterministically).
* ``GraphState`` holds JSON-primitive values only (no raw PII, no ORM objects),
  so the SqliteSaver checkpoints are portable and never contain unmasked text.
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Optional, TypedDict

from pydantic import BaseModel, Field

from core.models import Channel


class Language(str, Enum):
    EN = "en"
    FR = "fr"
    AR = "ar"
    ARABIZI = "arabizi"


class Intent(str, Enum):
    GREETING = "GREETING"
    FAQ = "FAQ"                    # hours, branch, payment, delivery zones, returns, VAT
    PRICE_QUOTE = "PRICE_QUOTE"    # -> Bridge
    STOCK_CHECK = "STOCK_CHECK"    # -> Bridge
    ORDER_ACCEPT = "ORDER_ACCEPT"  # -> Course
    ORDER_STATUS = "ORDER_STATUS"  # -> Course
    ORDER_CANCEL = "ORDER_CANCEL"  # -> Course
    SUPPORT = "SUPPORT"            # troubleshooting / warranty / RMA / ticket -> Dock
    HUMAN_REQUEST = "HUMAN_REQUEST"
    ABUSE = "ABUSE"
    OTHER = "OTHER"


class Route(str, Enum):
    ATLAS = "atlas"
    BRIDGE = "bridge"
    COURSE = "course"
    DOCK = "dock"
    LOCKED_HUMAN = "locked_human"
    THROTTLED = "throttled"


class Urgency(str, Enum):
    LOW = "low"
    NORMAL = "normal"
    URGENT = "urgent"


INTENT_ROUTES: dict[Intent, Route] = {
    Intent.GREETING: Route.ATLAS,
    Intent.FAQ: Route.ATLAS,
    Intent.OTHER: Route.ATLAS,
    Intent.PRICE_QUOTE: Route.BRIDGE,
    Intent.STOCK_CHECK: Route.BRIDGE,
    Intent.ORDER_ACCEPT: Route.COURSE,
    Intent.ORDER_STATUS: Route.COURSE,
    Intent.ORDER_CANCEL: Route.COURSE,
    Intent.SUPPORT: Route.DOCK,
    Intent.HUMAN_REQUEST: Route.LOCKED_HUMAN,
    Intent.ABUSE: Route.LOCKED_HUMAN,
}


# --------------------------------------------------------------------------
# LLM structured outputs
# --------------------------------------------------------------------------
class Entities(BaseModel):
    product_query: Optional[str] = Field(None, description="Product/brand/model/spec in clean English, no prices")
    quantity: Optional[int] = Field(None, ge=1, le=100_000, description="Requested unit count, if stated")
    urgency: Optional[Urgency] = Field(None, description="urgent (today/now/3ajil), normal (no rush), low")
    quote_id: Optional[str] = Field(None, description="Quote reference like Q-2026-1001, exactly as written")
    order_id: Optional[str] = Field(None, description="Order reference like SO-2026-0301")
    ticket_id: Optional[str] = Field(None, description="Ticket reference like T-2026-0501")
    serial_number: Optional[str] = Field(None, description="Device serial number (S/N)")
    model: Optional[str] = Field(None, description="Device brand + model for support cases")
    symptoms: Optional[str] = Field(None, description="Short English summary of the fault")
    claimed_unit_price_usd: Optional[float] = Field(None, description="Price the client CLAIMS they were quoted")
    wants_discount: bool = Field(False, description="Asks for wholesale/reseller/bulk discount or price match")
    wants_installation: bool = Field(False, description="Asks for installation / site survey / cabling labour")
    wants_proforma_or_credit: bool = Field(False, description="Tender, proforma, credit terms, NGO/bank paperwork")


class TriageResult(BaseModel):
    """Atlas's view of one inbound client message (already PII-masked)."""

    language: Language = Field(description="Client's language: en, fr, ar (Arabic script) or arabizi")
    intent: Intent
    normalized_query_en: str = Field(description="Clean English search query (Arabizi/FR/AR translated)")
    entities: Entities = Field(default_factory=Entities)
    sentiment_score: float = Field(0.0, ge=-1, le=1, description="-1 furious .. +1 happy")
    anger_score: float = Field(0.0, ge=0, le=1)
    human_request: bool = Field(False, description="Client explicitly asks for a human/manager")
    abusive: bool = Field(False, description="Insults, profanity or slurs aimed at staff/company")
    threat: bool = Field(False, description="Legal, physical or reputational threat")
    faq_topic: Optional[str] = Field(None, description="opening_hours|branches|contact|payment_methods|delivery_zones|returns_policy|vat_invoices")
    rationale: str = Field("", max_length=300)


class FaqAnswer(BaseModel):
    answer: str = Field(description="Answer in the client's language, ONLY from the provided policy context")
    grounded: bool = Field(description="True only if the context fully supports the answer")
    sources: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------
# Channel I/O
# --------------------------------------------------------------------------
class InboundMessage(BaseModel):
    channel: Channel = Channel.WHATSAPP
    sender_id: str = Field(description="Raw phone number or email (masked before any LLM call)")
    text: str
    display_name: Optional[str] = Field(None, description="WhatsApp profile / email From name (masked)")
    session_id: Optional[str] = None


class AgentReply(BaseModel):
    session_id: str
    client_hash: str
    route: Route
    agent: str
    text: str
    language: Language = Language.EN
    ai_locked: bool = False
    actions: list[str] = Field(default_factory=list)
    triage: Optional[dict[str, Any]] = None
    injection_flagged: bool = False
    llm_backend: str = "mock"
    llm_fallback_active: bool = False
    # provenance of every LLM call in this turn, e.g. ["triage=gemini-3.5-flash-lite",
    # "answer_faq=gemini-3.5-flash-lite (fallback from gemini-3.8-flash: gemini-3.8-flash: HTTP 503; ...)"]
    llm_calls: list[str] = Field(default_factory=list)
    llm_degraded: bool = False  # any call this turn was not served by the model that was asked first


# --------------------------------------------------------------------------
# LangGraph state (JSON primitives only)
# --------------------------------------------------------------------------
class GraphState(TypedDict, total=False):
    # identity (masked)
    session_id: str
    client_hash: str
    channel: str
    # this turn
    turn_text: str                 # masked + sanitized client text
    injection_flagged: bool
    injection_rules: list[str]
    triage: dict[str, Any]
    route: str
    handoff_to: Optional[str]      # agent-to-agent reroute within a turn (Course -> Bridge)
    reply: str
    actions: list[str]
    # persistent across turns (checkpointed)
    language: str
    ai_locked: bool
    lock_reason: Optional[str]
    active_agent: str
    anger_streak: int
    injection_attempts: int
    bridge_slots: dict[str, Any]
    course_slots: dict[str, Any]
    dock_slots: dict[str, Any]
    last_quote_id: Optional[str]
    handoff_thread_id: Optional[str]
    history: list[dict[str, str]]  # last N masked turns
