"""Internal staff email bus (simulated) behind a swap-ready adapter interface.

* ``EmailBus`` - the contract agents, the SLA monitor and the (Phase 5) Streamlit inbox use.
  A real Gmail adapter can implement the same methods later without touching the agents.
* ``PersistentEmailBus`` (Phase 4, default at runtime) - every outbound AI->staff email and
  every inbound staff reply is a row in ``email_messages`` (SQLite, WAL), linked to the
  ``pending_actions`` row, the client session and the quote/order/ticket reference, so
  threads survive restarts and are shared by the UI, the agents and the background scheduler.
* ``InMemoryEmailBus`` - process-local, used by fast unit tests.

Transactions: an agent passes its open session (``send(email, session=gs)``) so the email row
commits atomically with the ``pending_actions`` / ``quotes`` / ``draft_orders`` / ``tickets``
change it belongs to (and SQLite never sees two concurrent writers from one turn).

PII: every stored subject/body goes through :class:`core.security.EmailPIIGuard` (read-only
vault lookup). Only masked tokens (``CLIENT_xxxx``) survive; raw phones/emails/names are redacted.
``allow_raw_pii=True`` is honoured only when every recipient is a role allowed to unmask PII
(``cs_lead`` / ``management`` in ``config/staff_directory.json``).
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterator, Literal, Optional

from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from core.models import EmailKind, EmailMessage, utcnow
from core.security import EmailPIIGuard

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


def new_message_id() -> str:
    return f"<{uuid.uuid4().hex}@gcs-poc.example>"


class InternalEmail(BaseModel):
    message_id: str = Field(default_factory=new_message_id)
    thread_id: str
    sender: str = AI_SENDER
    to: list[str]
    cc: list[str] = Field(default_factory=list)
    subject: str
    body: str
    direction: Literal["outbound", "inbound"] = "outbound"  # outbound = AI -> staff
    kind: EmailKind = EmailKind.REQUEST
    action_type: Optional[str] = None
    action_id: Optional[int] = None
    client_hash: Optional[str] = None
    session_id: Optional[str] = None
    ref_type: Optional[str] = None
    ref_id: Optional[str] = None
    in_reply_to: Optional[str] = None
    allow_raw_pii: bool = False  # honoured only for unmask-authorized recipients
    pii_redacted: bool = False
    content_hash: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)
    processed_at: Optional[datetime] = None
    processing_result: Optional[str] = None

    # -- row mapping ------------------------------------------------------
    def to_row(self) -> EmailMessage:
        return EmailMessage(
            message_id=self.message_id, thread_id=self.thread_id, direction=self.direction, kind=self.kind,
            sender=self.sender, to_json=json.dumps(self.to), cc_json=json.dumps(self.cc), subject=self.subject,
            body=self.body, action_type=self.action_type, action_id=self.action_id, client_hash=self.client_hash,
            session_id=self.session_id, ref_type=self.ref_type, ref_id=self.ref_id, in_reply_to=self.in_reply_to,
            content_hash=self.content_hash, pii_redacted=self.pii_redacted, created_at=self.created_at,
            processed_at=self.processed_at, processing_result=self.processing_result,
        )

    @classmethod
    def from_row(cls, row: EmailMessage) -> "InternalEmail":
        return cls(
            message_id=row.message_id, thread_id=row.thread_id, sender=row.sender, to=json.loads(row.to_json or "[]"),
            cc=json.loads(row.cc_json or "[]"), subject=row.subject, body=row.body, direction=row.direction,  # type: ignore[arg-type]
            kind=row.kind, action_type=row.action_type, action_id=row.action_id, client_hash=row.client_hash,
            session_id=row.session_id, ref_type=row.ref_type, ref_id=row.ref_id, in_reply_to=row.in_reply_to,
            pii_redacted=row.pii_redacted, content_hash=row.content_hash, created_at=row.created_at,
            processed_at=row.processed_at, processing_result=row.processing_result,
        )


@dataclass
class ReceiveResult:
    email: InternalEmail
    duplicate: bool  # same message_id, or the same sender sent the same text on the same thread


_QUOTED_RE = re.compile(r"(?ims)^(-{2,}\s*original message\s*-{2,}|on .{0,120}wrote:).*\Z")


def content_hash(thread_id: str, sender: str, body: str) -> str:
    """Fingerprint of a staff reply (quoted history and whitespace ignored) for duplicate detection."""
    body = _QUOTED_RE.sub("", body)
    lines = [ln.strip().lower() for ln in body.splitlines() if ln.strip() and not ln.lstrip().startswith(">")]
    canon = f"{thread_id}|{sender.strip().lower()}|{' '.join(' '.join(lines).split())}"
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


class EmailBus(ABC):
    """Adapter contract (simulated bus now, Gmail API later)."""

    def __init__(self, pii_guard: Optional[EmailPIIGuard] = None, unmask_addresses: Optional[set[str]] = None):
        self.pii_guard = pii_guard or EmailPIIGuard()
        if unmask_addresses is None:
            try:
                from core.config import staff_directory

                sd = staff_directory()
                unmask_addresses = {d.email for k, d in sd.departments.items() if sd.can_unmask(k)}
            except Exception:  # noqa: BLE001 - config missing in a minimal test env -> nobody may see raw PII
                unmask_addresses = set()
        self.unmask_addresses = {a.lower() for a in unmask_addresses}

    # -- PII guard ----------------------------------------------------------
    def _guard(self, email: InternalEmail) -> InternalEmail:
        recipients = {a.lower() for a in email.to + email.cc}
        if email.allow_raw_pii and recipients and recipients <= self.unmask_addresses:
            return email
        subject, r1 = self.pii_guard.scrub(email.subject)
        body, r2 = self.pii_guard.scrub(email.body)
        return email.model_copy(update={"subject": subject, "body": body, "allow_raw_pii": False,
                                        "pii_redacted": email.pii_redacted or r1 or r2})

    # -- contract -------------------------------------------------------------
    @abstractmethod
    def send(self, email: InternalEmail, session: Any = None) -> InternalEmail:
        """Persist/send an email. ``session``: the caller's open DB session (atomic with its state change)."""

    @abstractmethod
    def receive(self, email: InternalEmail) -> ReceiveResult:
        """Accept an inbound staff reply (idempotent on message_id and on duplicate content)."""

    @abstractmethod
    def get(self, message_id: str) -> Optional[InternalEmail]: ...

    @abstractmethod
    def all(self) -> list[InternalEmail]: ...

    @abstractmethod
    def claim(self, message_id: str, result: str, now: datetime, session: Any = None) -> bool:
        """Mark an inbound email processed exactly once; False if it was already processed."""

    @abstractmethod
    def set_result(self, message_id: str, result: str, session: Any = None) -> None: ...

    def thread(self, thread_id: str) -> list[InternalEmail]:
        return [e for e in self.all() if e.thread_id == thread_id]

    def outbox_for(self, address: str) -> list[InternalEmail]:
        return [e for e in self.all() if address in e.to or address in e.cc]

    inbox_for = outbox_for  # staff mailbox view (Phase 5 UI)

    def unprocessed_inbound(self) -> list[InternalEmail]:
        return [e for e in self.all() if e.direction == "inbound" and e.processed_at is None]

    def threads(self) -> dict[str, list[InternalEmail]]:
        out: dict[str, list[InternalEmail]] = {}
        for e in self.all():
            out.setdefault(e.thread_id, []).append(e)
        return out

    def _prepare_inbound(self, email: InternalEmail) -> InternalEmail:
        email = email.model_copy(update={"direction": "inbound", "kind": EmailKind.STAFF_REPLY,
                                         "processed_at": None, "processing_result": None})
        email = email.model_copy(update={"content_hash": content_hash(email.thread_id, email.sender, email.body)})
        return self._guard(email)


# --------------------------------------------------------------------------
# In-memory (unit tests)
# --------------------------------------------------------------------------
class InMemoryEmailBus(EmailBus):
    def __init__(self, pii_guard: Optional[EmailPIIGuard] = None, unmask_addresses: Optional[set[str]] = None) -> None:
        super().__init__(pii_guard, unmask_addresses)
        self._messages: dict[str, InternalEmail] = {}
        self._lock = threading.Lock()

    def send(self, email: InternalEmail, session: Any = None) -> InternalEmail:
        email = self._guard(email)
        with self._lock:
            self._messages[email.message_id] = email
        return email

    def receive(self, email: InternalEmail) -> ReceiveResult:
        email = self._prepare_inbound(email)
        with self._lock:
            if email.message_id in self._messages:
                return ReceiveResult(self._messages[email.message_id], True)
            twin = next((e for e in self._messages.values()
                         if e.direction == "inbound" and e.content_hash == email.content_hash), None)
            if twin is not None:
                return ReceiveResult(twin, True)
            self._messages[email.message_id] = email
        return ReceiveResult(email, False)

    def get(self, message_id: str) -> Optional[InternalEmail]:
        with self._lock:
            return self._messages.get(message_id)

    def all(self) -> list[InternalEmail]:
        with self._lock:
            return sorted(self._messages.values(), key=lambda e: e.created_at)

    def claim(self, message_id: str, result: str, now: datetime, session: Any = None) -> bool:
        with self._lock:
            e = self._messages.get(message_id)
            if e is None or e.processed_at is not None:
                return False
            self._messages[message_id] = e.model_copy(update={"processed_at": now, "processing_result": result})
            return True

    def set_result(self, message_id: str, result: str, session: Any = None) -> None:
        with self._lock:
            e = self._messages.get(message_id)
            if e is not None:
                self._messages[message_id] = e.model_copy(update={"processing_result": result})


# --------------------------------------------------------------------------
# Persistent (SQLite / Postgres via SQLModel)
# --------------------------------------------------------------------------
class PersistentEmailBus(EmailBus):
    """``email_messages``-backed bus. Thread-safe: every call uses its own short-lived session
    unless the caller passes an open one (agent transaction)."""

    def __init__(self, engine: Engine, pii_guard: Optional[EmailPIIGuard] = None,
                 unmask_addresses: Optional[set[str]] = None) -> None:
        super().__init__(pii_guard or EmailPIIGuard(engine), unmask_addresses)
        self.engine = engine

    @contextmanager
    def _session(self, session: Any = None) -> Iterator[Any]:
        if session is not None:
            yield session  # caller owns commit/rollback
            return
        with Session(self.engine, expire_on_commit=False) as s:
            try:
                yield s
                s.commit()
            except Exception:
                s.rollback()
                raise

    def send(self, email: InternalEmail, session: Any = None) -> InternalEmail:
        email = self._guard(email)
        with self._session(session) as s:
            s.add(email.to_row())
        return email

    def receive(self, email: InternalEmail) -> ReceiveResult:
        email = self._prepare_inbound(email)
        with self._session() as s:
            existing = s.get(EmailMessage, email.message_id)
            if existing is not None:
                return ReceiveResult(InternalEmail.from_row(existing), True)
            twin = s.exec(select(EmailMessage).where(EmailMessage.direction == "inbound",
                                                     EmailMessage.content_hash == email.content_hash)).first()
            if twin is not None:
                return ReceiveResult(InternalEmail.from_row(twin), True)
            s.add(email.to_row())
        return ReceiveResult(email, False)

    def get(self, message_id: str) -> Optional[InternalEmail]:
        with Session(self.engine) as s:
            row = s.get(EmailMessage, message_id)
            return InternalEmail.from_row(row) if row is not None else None

    def all(self) -> list[InternalEmail]:
        with Session(self.engine) as s:
            rows = s.exec(select(EmailMessage).order_by(EmailMessage.created_at, EmailMessage.message_id)).all()
            return [InternalEmail.from_row(r) for r in rows]

    def thread(self, thread_id: str) -> list[InternalEmail]:
        with Session(self.engine) as s:
            rows = s.exec(select(EmailMessage).where(EmailMessage.thread_id == thread_id)
                          .order_by(EmailMessage.created_at)).all()
            return [InternalEmail.from_row(r) for r in rows]

    def unprocessed_inbound(self) -> list[InternalEmail]:
        with Session(self.engine) as s:
            rows = s.exec(select(EmailMessage).where(EmailMessage.direction == "inbound",
                                                     EmailMessage.processed_at.is_(None))  # type: ignore[union-attr]
                          .order_by(EmailMessage.created_at)).all()
            return [InternalEmail.from_row(r) for r in rows]

    def claim(self, message_id: str, result: str, now: datetime, session: Any = None) -> bool:
        stmt = (update(EmailMessage)
                .where(EmailMessage.message_id == message_id, EmailMessage.processed_at.is_(None))  # type: ignore[union-attr]
                .values(processed_at=now, processing_result=result))
        with self._session(session) as s:
            return s.exec(stmt).rowcount == 1

    def set_result(self, message_id: str, result: str, session: Any = None) -> None:
        stmt = update(EmailMessage).where(EmailMessage.message_id == message_id).values(processing_result=result)
        with self._session(session) as s:
            s.exec(stmt)
