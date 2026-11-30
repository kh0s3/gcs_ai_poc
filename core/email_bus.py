"""Internal staff email bus (simulated) behind a swap-ready interface.

Phase 3 scope: the ``EmailBus`` contract + an in-memory implementation that the
agents use to open/continue internal threads (Pricing Manager, Procurement,
Stock, Sales, technicians, CS Lead). Phase 4 adds a persistent bus and the
inbound-reply handler that wakes paused agents; a real Gmail adapter can later
implement the same interface without touching the agents.

Only masked client tokens (``CLIENT_xxxx``) ever appear in these emails.
"""
from __future__ import annotations

import threading
import uuid
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

from core.models import utcnow

AI_SENDER = "gcs-ai-assistant@gcs-poc.example"

THREAD_KINDS = {
    "QUOTE_APPROVAL": "PRICING",
    "ORDER_PREPARATION": "ORDER",
    "TECH_UPDATE": "TECH",
    "HUMAN_HANDOFF": "HANDOFF",
}


def new_thread_id(action_type: str) -> str:
    kind = THREAD_KINDS.get(str(action_type), "MISC")
    return f"THR-{kind}-{uuid.uuid4().hex[:8].upper()}"


class InternalEmail(BaseModel):
    message_id: str = Field(default_factory=lambda: f"<{uuid.uuid4().hex}@gcs-poc.example>")
    thread_id: str
    sender: str = AI_SENDER
    to: list[str]
    cc: list[str] = Field(default_factory=list)
    subject: str
    body: str
    direction: Literal["outbound", "inbound"] = "outbound"  # outbound = AI -> staff
    action_type: Optional[str] = None
    client_hash: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)


class EmailBus(ABC):
    """Adapter contract (simulated bus now, Gmail API later)."""

    @abstractmethod
    def send(self, email: InternalEmail) -> InternalEmail: ...

    @abstractmethod
    def thread(self, thread_id: str) -> list[InternalEmail]: ...

    @abstractmethod
    def all(self) -> list[InternalEmail]: ...

    def outbox_for(self, address: str) -> list[InternalEmail]:
        return [e for e in self.all() if address in e.to or address in e.cc]


class InMemoryEmailBus(EmailBus):
    def __init__(self) -> None:
        self._messages: list[InternalEmail] = []
        self._lock = threading.Lock()

    def send(self, email: InternalEmail) -> InternalEmail:
        with self._lock:
            self._messages.append(email)
        return email

    def thread(self, thread_id: str) -> list[InternalEmail]:
        return [e for e in self.all() if e.thread_id == thread_id]

    def all(self) -> list[InternalEmail]:
        with self._lock:
            return list(self._messages)
