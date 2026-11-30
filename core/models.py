"""All SQLite table schemas for the GCS PoC (SQLModel).

Conventions
-----------
* Timestamps are **timezone-aware UTC** (:func:`utcnow`). SQLModel's UTCDateTime
  stores them as UTC in SQLite and returns aware UTC values (``timestamptz`` on Postgres).
* Money is USD (Lebanese market prices in fresh dollars), rounded to 2 decimals.
* Live state (stock, quotes, orders, tickets, pending actions) lives ONLY here,
  never in RAG and never in the legacy CSVs.
* ``products_inventory.supplier_cost_usd`` is confidential: no agent tool may
  ever return it (prompt-injection target for the adversarial tests).
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from enum import Enum
from typing import Any, Optional

from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    """Timezone-aware UTC now (SQLModel rejects naive datetimes)."""
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- #
# Enums
# --------------------------------------------------------------------------- #
class PiiType(str, Enum):
    CLIENT = "CLIENT"  # sender identity (WhatsApp phone / email address)
    PHONE = "PHONE"
    EMAIL = "EMAIL"
    NAME = "NAME"


class Channel(str, Enum):
    WHATSAPP = "WHATSAPP"
    EMAIL = "EMAIL"
    VOICE = "VOICE"


class AgentName(str, Enum):
    ATLAS = "atlas"
    BRIDGE = "bridge"
    COURSE = "course"
    DOCK = "dock"
    HUMAN = "human"


class QuoteSource(str, Enum):
    HOT_MODEL = "HOT_MODEL"  # autonomous fixed price
    PRICING_MANAGER = "PRICING_MANAGER"  # human-approved via email thread


class QuoteStatus(str, Enum):
    ISSUED = "ISSUED"
    ACCEPTED = "ACCEPTED"
    CONVERTED = "CONVERTED"  # turned into a draft order
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"


class OrderStatus(str, Enum):
    DRAFT = "DRAFT"
    SENT_TO_TEAMS = "SENT_TO_TEAMS"
    READY_CONFIRMED = "READY_CONFIRMED"  # only after Stock-team email
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


class TicketStatus(str, Enum):
    OPEN = "OPEN"
    WAITING_TECH = "WAITING_TECH"
    IN_REPAIR = "IN_REPAIR"
    RMA_APPROVED = "RMA_APPROVED"  # only after technician email
    RESOLVED = "RESOLVED"
    CLOSED = "CLOSED"


class ActionType(str, Enum):
    QUOTE_APPROVAL = "QUOTE_APPROVAL"
    ORDER_PREPARATION = "ORDER_PREPARATION"
    TECH_UPDATE = "TECH_UPDATE"
    HUMAN_HANDOFF = "HUMAN_HANDOFF"


class ActionStatus(str, Enum):
    WAITING_INTERNAL = "WAITING_INTERNAL"
    RESOLVED = "RESOLVED"
    ESCALATED = "ESCALATED"
    CANCELLED = "CANCELLED"


# --------------------------------------------------------------------------- #
# Tables
# --------------------------------------------------------------------------- #
class PiiVault(SQLModel, table=True):
    """Token <-> raw PII mapping. Only CS Lead / management may unmask.

    PoC note: raw values are stored in plaintext in the local DB; production
    would encrypt ``raw_value`` with a KMS-managed key.
    """

    __tablename__ = "pii_vault"

    token: str = Field(primary_key=True, max_length=40)  # e.g. CLIENT_8841
    pii_type: PiiType = Field(index=True)
    value_hash: str = Field(index=True, unique=True, max_length=64)  # salted SHA-256
    raw_value: str
    created_at: datetime = Field(default_factory=utcnow)


class ClientSession(SQLModel, table=True):
    __tablename__ = "sessions"

    session_id: str = Field(primary_key=True, max_length=64)
    client_hash: str = Field(index=True, max_length=40)
    channel: Channel = Field(default=Channel.WHATSAPP)
    active_agent: AgentName = Field(default=AgentName.ATLAS)
    ai_locked: bool = Field(default=False)
    lock_reason: Optional[str] = None
    escalated_to: Optional[str] = None
    sentiment_score: float = Field(default=0.0)  # -1 (furious) .. +1 (happy)
    urgency: str = Field(default="normal")  # low | normal | high | critical
    detected_language: Optional[str] = None
    message_count: int = Field(default=0)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class ProductInventory(SQLModel, table=True):
    __tablename__ = "products_inventory"

    sku: str = Field(primary_key=True, max_length=60)
    brand: str = Field(index=True)
    model: str
    category: str = Field(index=True)
    description: str
    stock_qty: int = Field(default=0)
    location: str = Field(default="Main Warehouse")
    lead_time_days: int = Field(default=7)
    supplier_cost_usd: Optional[float] = None  # CONFIDENTIAL - never exposed by tools
    is_active: bool = Field(default=True)
    last_synced_at: datetime = Field(default_factory=utcnow)


class HotModel(SQLModel, table=True):
    """Fixed-price items Bridge may quote autonomously."""

    __tablename__ = "hot_models"

    sku: str = Field(primary_key=True, foreign_key="products_inventory.sku", max_length=60)
    fixed_price_usd: float
    max_autoquote_qty: int = Field(default=10)  # above this -> Pricing Manager
    valid_until: date


class ProductWarranty(SQLModel, table=True):
    """Serial-level warranty registry (imported from legacy sales exports)."""

    __tablename__ = "products_warranty"

    serial_number: str = Field(primary_key=True, max_length=60)
    sku: str = Field(foreign_key="products_inventory.sku", index=True, max_length=60)
    client_hash: str = Field(index=True, max_length=40)
    purchase_date: date
    warranty_months: int
    warranty_end: date
    coverage_terms: str
    exclusions: str
    rma_policy: str


class Quote(SQLModel, table=True):
    __tablename__ = "quotes"

    quote_id: str = Field(primary_key=True, max_length=30)  # Q-2026-1001
    client_hash: str = Field(index=True, max_length=40)
    sku: str = Field(foreign_key="products_inventory.sku", max_length=60)
    quantity: int
    unit_price_usd: float
    total_usd: float
    source: QuoteSource
    status: QuoteStatus = Field(default=QuoteStatus.ISSUED, index=True)
    signature: str = Field(max_length=64)  # HMAC over signing_fields() - anti-tamper
    email_thread_id: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)
    valid_until: datetime

    def signing_fields(self) -> dict[str, Any]:
        return {
            "quote_id": self.quote_id,
            "client_hash": self.client_hash,
            "sku": self.sku,
            "quantity": int(self.quantity),
            "unit_price_usd": f"{self.unit_price_usd:.2f}",
            "total_usd": f"{self.total_usd:.2f}",
            "valid_until": self.valid_until.replace(microsecond=0).isoformat(),
        }


class DraftOrder(SQLModel, table=True):
    __tablename__ = "draft_orders"

    order_id: str = Field(primary_key=True, max_length=30)  # SO-2026-0301
    quote_id: str = Field(foreign_key="quotes.quote_id", index=True, max_length=30)
    client_hash: str = Field(index=True, max_length=40)
    status: OrderStatus = Field(default=OrderStatus.DRAFT, index=True)
    expected_eta: Optional[datetime] = None
    stock_confirmed: bool = Field(default=False)
    stock_confirmed_at: Optional[datetime] = None
    email_thread_id: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Ticket(SQLModel, table=True):
    __tablename__ = "tickets"

    ticket_id: str = Field(primary_key=True, max_length=30)  # T-2026-0501
    client_hash: str = Field(index=True, max_length=40)
    serial_number: Optional[str] = Field(default=None, index=True, max_length=60)
    sku: Optional[str] = Field(default=None, foreign_key="products_inventory.sku", max_length=60)
    issue_summary: str
    status: TicketStatus = Field(default=TicketStatus.OPEN, index=True)
    assigned_tech_email: Optional[str] = None
    rma_authorized: bool = Field(default=False)  # only True after technician email
    last_tech_update: Optional[str] = None
    email_thread_id: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class PendingAction(SQLModel, table=True):
    """Anything waiting on a human department; polled by the SLA tracker."""

    __tablename__ = "pending_actions"

    action_id: Optional[int] = Field(default=None, primary_key=True)
    client_hash: str = Field(index=True, max_length=40)
    active_agent: AgentName
    action_type: ActionType
    waiting_on_dept: str  # pricing_manager | procurement | stock | technician | cs_lead
    assigned_staff_email: str
    email_thread_id: str = Field(index=True)
    payload_json: str = Field(default="{}")
    created_at: datetime = Field(default_factory=utcnow)
    sla_deadline_at: datetime = Field(index=True)
    status: ActionStatus = Field(default=ActionStatus.WAITING_INTERNAL, index=True)
    reminder_count: int = Field(default=0)
    last_reminder_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None

    def get_payload(self) -> dict[str, Any]:
        return json.loads(self.payload_json or "{}")

    def set_payload(self, payload: dict[str, Any]) -> None:
        self.payload_json = json.dumps(payload, default=str, ensure_ascii=False)


class EmailKind(str, Enum):
    REQUEST = "REQUEST"              # agent opens a thread (quote / order / ticket / handoff)
    NOTIFICATION = "NOTIFICATION"    # agent follow-up on a thread (cancel, ETA check, forwarded client msg)
    REMINDER = "REMINDER"            # SLA monitor nudge
    ESCALATION = "ESCALATION"        # SLA monitor -> CS Lead / management after max reminders
    STAFF_REPLY = "STAFF_REPLY"      # inbound reply from a staff member (wakes an agent)
    SYSTEM_REPLY = "SYSTEM_REPLY"    # agent's automatic answer to a staff reply (ack / "need SKU" ...)


class EmailMessage(SQLModel, table=True):
    """Persisted internal email (Phase 4). Outbound AI->staff and inbound staff->AI on shared threads.

    Bodies are PII-guarded before they are stored: only masked client tokens may appear
    (``pii_redacted`` records that the guard had to redact something).
    """

    __tablename__ = "email_messages"

    message_id: str = Field(primary_key=True, max_length=120)
    thread_id: str = Field(index=True, max_length=40)
    direction: str = Field(index=True, max_length=10)  # outbound | inbound
    kind: EmailKind = Field(default=EmailKind.REQUEST, index=True)
    sender: str
    to_json: str = Field(default="[]")
    cc_json: str = Field(default="[]")
    subject: str
    body: str
    action_type: Optional[str] = Field(default=None, max_length=30)
    action_id: Optional[int] = Field(default=None, foreign_key="pending_actions.action_id", index=True)
    client_hash: Optional[str] = Field(default=None, index=True, max_length=40)
    session_id: Optional[str] = Field(default=None, index=True, max_length=64)
    ref_type: Optional[str] = Field(default=None, max_length=20)  # quote_request | quote | order | ticket | handoff
    ref_id: Optional[str] = Field(default=None, index=True, max_length=60)
    in_reply_to: Optional[str] = Field(default=None, max_length=120)
    content_hash: Optional[str] = Field(default=None, index=True, max_length=64)  # inbound de-duplication
    pii_redacted: bool = Field(default=False)
    created_at: datetime = Field(default_factory=utcnow, index=True)
    processed_at: Optional[datetime] = None          # inbound only: claimed/processed by a wake-up
    processing_result: Optional[str] = None          # e.g. quote_issued:Q-2026-1005 | ignored:action_resolved


class ClientNotification(SQLModel, table=True):
    """Client-facing message produced asynchronously by a staff-reply wake-up (client chat outbox).

    ``source_message_id`` is UNIQUE: one staff email can never notify the client twice.
    """

    __tablename__ = "client_notifications"

    notification_id: Optional[int] = Field(default=None, primary_key=True)
    session_id: Optional[str] = Field(default=None, index=True, max_length=64)
    client_hash: str = Field(index=True, max_length=40)
    agent: AgentName
    language: str = Field(default="en", max_length=10)
    text: str
    kind: str = Field(max_length=40)  # quote_issued | quote_declined | eta_update | order_ready | ticket_update ...
    action_id: Optional[int] = Field(default=None, foreign_key="pending_actions.action_id")
    source_message_id: str = Field(unique=True, max_length=120)
    created_at: datetime = Field(default_factory=utcnow, index=True)
    delivered_at: Optional[datetime] = None


ALL_TABLES = [
    "pii_vault",
    "sessions",
    "products_inventory",
    "hot_models",
    "products_warranty",
    "quotes",
    "draft_orders",
    "tickets",
    "pending_actions",
    "email_messages",
    "client_notifications",
]
