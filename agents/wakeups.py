"""Staff-reply wake-ups (Phase 4): an internal email reply resumes the paused agent.

    staff reply --(bus.receive: persisted, PII-guarded, de-duplicated)--> StaffReplyProcessor.process()
        QUOTE_APPROVAL    -> BRIDGE  pricing_manager: signed PRICING_MANAGER quote | decline
                                     procurement: stock ETA relayed, thread handed to the Pricing Manager
        ORDER_PREPARATION -> COURSE  stock: READY (stock_confirmed) | delay + new ETA | dispatched/delivered
                                     sales/procurement: dispatch/delivery only AFTER Stock confirmed | ETA
        TECH_UPDATE       -> DOCK    assigned technician: ticket status / diagnosis / ETA / RMA (staff-only notes stripped)
        HUMAN_HANDOFF     -> ATLAS   cs_lead: acknowledged (stops SLA nudges) | UNLOCK (AI resumes) | CLIENT: relay
    --> client_notifications row (+ message appended to the client's LangGraph thread)

Exactly-once & safety guarantees
* ``bus.receive`` drops re-deliveries (same message_id) and identical re-sends (same sender, thread and text).
* Each wake-up runs in ONE agent transaction that first *claims* the inbound row
  (``UPDATE email_messages SET processed_at=... WHERE processed_at IS NULL``); a concurrent or
  repeated run sees rowcount 0 and does nothing. ``client_notifications.source_message_id`` is UNIQUE.
* Replies to RESOLVED/CANCELLED actions, cancelled orders or closed tickets are stored and answered
  on the thread, but change nothing and never message the client.
* Only the right sender may unlock a step: prices only from the Pricing Manager, "ready" only from
  Stock, ticket updates only from the assigned technician, unlock only from the CS Lead.
* Every table access goes through the owning agent's ``AgentDB`` boundary.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Callable, Optional

from sqlmodel import Session, select

from agents.deps import AgentDeps
from agents.i18n import t
from agents.staff_replies import parse_pricing_reply, parse_stock_reply, parse_tech_reply, strip_quoted
from agents.tools import AgentDB, GuardedSession, as_utc, email_on_thread, next_id
from core.email_bus import AI_SENDER, InternalEmail
from core.models import (
    ActionStatus,
    ActionType,
    AgentName,
    ClientNotification,
    ClientSession,
    DraftOrder,
    EmailKind,
    OrderStatus,
    PendingAction,
    ProductInventory,
    Quote,
    QuoteSource,
    QuoteStatus,
    Ticket,
    TicketStatus,
)
from core.security import sign_payload

log = logging.getLogger(__name__)

AGENT_FOR_ACTION = {
    ActionType.QUOTE_APPROVAL: AgentName.BRIDGE,
    ActionType.ORDER_PREPARATION: AgentName.COURSE,
    ActionType.TECH_UPDATE: AgentName.DOCK,
    ActionType.HUMAN_HANDOFF: AgentName.ATLAS,
}
TERMINAL = (ActionStatus.RESOLVED, ActionStatus.CANCELLED)
_STATUS_PHRASE = {
    TicketStatus.IN_REPAIR: "Your device is being worked on by our technician.",
    TicketStatus.RMA_APPROVED: "Our technician approved a replacement (RMA) for your device.",
    TicketStatus.RESOLVED: "Your device has been repaired and is ready for pickup.",
    TicketStatus.WAITING_TECH: "Your case is with our technician.",
    TicketStatus.OPEN: "Your case is open with our technical team.",
    TicketStatus.CLOSED: "Your case has been closed.",
}


@dataclass
class WakeResult:
    message_id: str
    thread_id: str
    status: str            # processed | duplicate | ignored | rejected | needs_input | no_action | error
    result: str            # machine-readable detail, also stored in email_messages.processing_result
    agent: Optional[str] = None
    action_id: Optional[int] = None
    client_text: Optional[str] = None
    notification_id: Optional[int] = None


@dataclass
class _Outcome:
    status: str
    result: str
    client_text: Optional[str] = None
    client_kind: Optional[str] = None
    notify_agent: Optional[AgentName] = None
    state_update: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None


class StaffReplyProcessor:
    """Turns staff email replies into agent actions. Safe to call from the UI thread and the scheduler."""

    def __init__(self, deps: AgentDeps, assistant: Any = None):
        self.d = deps
        self.assistant = assistant  # GcsAssistant (optional): mirrors client messages into the LangGraph thread

    # ------------------------------------------------------------------ #
    # Entry points
    # ------------------------------------------------------------------ #
    def submit_reply(self, thread_id: str, sender: str, body: str, *, subject: Optional[str] = None,
                     message_id: Optional[str] = None, now=None) -> WakeResult:
        """Simulated staff 'Reply' button / future Gmail webhook: persist then process."""
        now = now or self.d.clock()
        if subject is None:
            first = next(iter(self.d.bus.thread(thread_id)), None)
            subject = _re(first.subject if first else thread_id)
        email = InternalEmail(thread_id=thread_id, sender=sender.strip().lower(), to=[AI_SENDER], subject=subject,
                              body=body, direction="inbound", created_at=now,
                              **({"message_id": message_id} if message_id else {}))
        received = self.d.bus.receive(email)
        if received.duplicate:
            e = received.email
            return WakeResult(e.message_id, e.thread_id, "duplicate", e.processing_result or "duplicate")
        return self.process(received.email.message_id, now=now)

    def process_pending(self, now=None) -> list[WakeResult]:
        """Process every unprocessed inbound email (scheduler tick / Gmail poller)."""
        return [self.process(e.message_id, now=now) for e in self.d.bus.unprocessed_inbound()]

    def process(self, message_id: str, now=None) -> WakeResult:
        now = now or self.d.clock()
        email = self.d.bus.get(message_id)
        if email is None:
            return WakeResult(message_id, "", "error", "error:message_not_found")
        if email.processed_at is not None:
            return WakeResult(message_id, email.thread_id, "duplicate", email.processing_result or "already_processed")
        action = self._action_for_thread(email.thread_id)
        if action is None:
            return self._close_without_action(email, now)
        agent = AGENT_FOR_ACTION[action.action_type]
        try:
            res, notif_id = self._run(agent, email, action.action_id, now)
        except Exception as exc:  # noqa: BLE001 - never leave a poison message to be retried forever
            log.exception("wake-up failed for %s", message_id)
            with AgentDB(self.d.engine, agent.value).session() as gs:
                self.d.bus.claim(message_id, f"error:{type(exc).__name__}", now, session=gs)
            return WakeResult(message_id, email.thread_id, "error", f"error:{type(exc).__name__}: {exc}"[:200],
                              agent.value, action.action_id)
        if res is None:
            return WakeResult(message_id, email.thread_id, "duplicate", "already_processed", agent.value, action.action_id)
        if res.state_update is not None:
            self._mirror_to_graph(action.get_payload().get("session_id"), agent, res)
        return WakeResult(message_id, email.thread_id, res.status, res.result, agent.value, action.action_id,
                          res.client_text, notif_id)

    # ------------------------------------------------------------------ #
    # Plumbing
    # ------------------------------------------------------------------ #
    def _action_for_thread(self, thread_id: str) -> Optional[PendingAction]:
        with Session(self.d.engine, expire_on_commit=False) as s:  # routing lookup only (read)
            rows = s.exec(select(PendingAction).where(PendingAction.email_thread_id == thread_id)
                          .order_by(PendingAction.action_id.desc())).all()  # type: ignore[union-attr]
            open_rows = [r for r in rows if r.status not in TERMINAL]
            return (open_rows or rows or [None])[0]

    def _close_without_action(self, email: InternalEmail, now) -> WakeResult:
        with AgentDB(self.d.engine, "atlas").session() as gs:
            if not self.d.bus.claim(email.message_id, "ignored:no_pending_action", now, session=gs):
                return WakeResult(email.message_id, email.thread_id, "duplicate", "already_processed")
        return WakeResult(email.message_id, email.thread_id, "no_action", "ignored:no_pending_action")

    def _run(self, agent: AgentName, email: InternalEmail, action_id: int, now):
        handler = {AgentName.BRIDGE: self._bridge, AgentName.COURSE: self._course,
                   AgentName.DOCK: self._dock, AgentName.ATLAS: self._atlas}[agent]
        with AgentDB(self.d.engine, agent.value).session() as gs:
            if not self.d.bus.claim(email.message_id, "processing", now, session=gs):  # takes the write lock first
                return None, None
            action = gs.get(PendingAction, action_id)
            payload = action.get_payload()
            res: _Outcome = handler(gs, email, action, payload, now)
            notif_id = None
            if res.client_text:
                notif = ClientNotification(
                    session_id=payload.get("session_id"), client_hash=action.client_hash,
                    agent=res.notify_agent or agent, language=payload.get("language") or "en", text=res.client_text,
                    kind=res.client_kind or res.result.split(":")[0], action_id=action.action_id,
                    source_message_id=email.message_id, created_at=now)
                gs.add(notif)
                gs.flush()
                notif_id = notif.notification_id
            self.d.bus.set_result(email.message_id, res.result, session=gs)
            return res, notif_id

    def _sender_role(self, sender: str) -> Optional[str]:
        sender = sender.strip().lower()
        for key, dept in self.d.staff.departments.items():
            if dept.email.lower() == sender:
                return key
        for tech in self.d.staff.technicians.values():
            if tech.email.lower() == sender:
                return "technician"
        return None

    def _system_reply(self, gs: GuardedSession, email: InternalEmail, action: PendingAction, body: str,
                      to: Optional[list[str]] = None, now=None) -> None:
        email_on_thread(self.d.bus, email.thread_id, to or [email.sender], [], _re(email.subject)[:200], body,
                        action.client_hash, action.action_type.value, gs=gs, kind=EmailKind.SYSTEM_REPLY,
                        action_id=action.action_id, session_id=action.get_payload().get("session_id"),
                        in_reply_to=email.message_id, now=now)

    def _guard_common(self, gs, email, action, now, allowed_roles: set[str], *, allow_terminal: bool = False
                      ) -> Optional[_Outcome]:
        role = self._sender_role(email.sender)
        if role is None or role not in allowed_roles:
            self._system_reply(gs, email, action, f"Reply from {email.sender} was recorded but NOT applied: this step "
                               f"can only be completed by {', '.join(sorted(allowed_roles))}. No client message was sent.",
                               now=now)
            return _Outcome("rejected", f"rejected:unauthorized_sender:{role or 'external'}")
        if not allow_terminal and action.status in TERMINAL:
            self._system_reply(gs, email, action, f"This request is already {action.status.value}. Your reply was "
                               "recorded but nothing was changed and the client was not messaged again.", now=now)
            return _Outcome("ignored", f"ignored:action_{action.status.value.lower()}")
        return None

    def _renew(self, action: PendingAction, now, *, reset_reminders: bool = True) -> None:
        action.sla_deadline_at = now + self.d.rules.sla_window(action.action_type, demo_fast=self.d.demo_fast_sla)
        if reset_reminders:
            action.reminder_count = 0
        if action.status is ActionStatus.ESCALATED:
            action.status = ActionStatus.WAITING_INTERNAL  # the department answered: back to normal tracking

    @staticmethod
    def _resolve(gs: GuardedSession, action: PendingAction, now, **payload_updates) -> None:
        action.status, action.resolved_at = ActionStatus.RESOLVED, now
        if payload_updates:
            action.set_payload({**action.get_payload(), **payload_updates})
        gs.add(action)

    # ------------------------------------------------------------------ #
    # BRIDGE - Pricing Manager / Procurement
    # ------------------------------------------------------------------ #
    def _bridge(self, gs, email, action, payload, now) -> _Outcome:
        guard = self._guard_common(gs, email, action, now, {"pricing_manager", "procurement"})
        if guard:
            return guard
        role = self._sender_role(email.sender)
        d = parse_pricing_reply(email.body)
        lang = payload.get("language") or "en"
        item = payload.get("item") or payload.get("sku") or "your request"
        qty = payload.get("quantity")

        if role == "procurement":
            note = " A price in this reply was ignored: only the Pricing Manager can approve prices." if d.has_price else ""
            if d.eta_days is None:
                self._system_reply(gs, email, action, "No stock ETA found. Please reply with e.g. 'ETA 10 days'." + note,
                                   now=now)
                return _Outcome("needs_input", "needs_input:eta")
            pm = self.d.staff.email_for("pricing_manager")
            action.waiting_on_dept, action.assigned_staff_email = "pricing_manager", pm
            action.set_payload({**payload, "eta_days": d.eta_days})
            self._renew(action, now)
            gs.add(action)
            self._system_reply(gs, email, action, f"Procurement ETA ~{d.eta_days} days relayed to client "
                               f"{action.client_hash}. Pricing Manager: please reply on this thread with the approved "
                               "unit price and validity." + note, to=[pm, email.sender], now=now)
            return _Outcome("processed", f"eta_relayed:{d.eta_days}d", t("stock_eta_update", lang, product=item,
                            days=d.eta_days), "eta_update", state_update=lambda v: {})

        # pricing manager
        if d.declined:
            self._resolve(gs, action, now, decision="declined")
            self._system_reply(gs, email, action, f"Decline recorded. Client {action.client_hash} was told a sales "
                               "representative will follow up. No price was sent.", now=now)
            return _Outcome("processed", "quote_declined", t("quote_declined", lang, product=item), "quote_declined",
                            state_update=_drop_pending(email.thread_id))
        if not d.has_price:
            if d.eta_days is not None:
                action.set_payload({**payload, "eta_days": d.eta_days})
                self._renew(action, now)
                gs.add(action)
                return _Outcome("processed", f"eta_relayed:{d.eta_days}d", t("stock_eta_update", lang, product=item,
                                days=d.eta_days), "eta_update", state_update=lambda v: {})
            self._system_reply(gs, email, action, "No approved price found in your reply. Please answer like: "
                               "'APPROVED unit price USD 1450, valid 72h' (or 'declined').", now=now)
            return _Outcome("needs_input", "needs_input:price")

        sku = d.sku or payload.get("sku")
        product = gs.get(ProductInventory, sku) if sku else None
        if product is None:
            self._system_reply(gs, email, action, "This request is not tied to a single catalogue item. Please reply "
                               "with the SKU to quote, e.g. 'SKU: DELL-R250-E2314, unit price USD 1450, valid 72h'.",
                               now=now)
            return _Outcome("needs_input", "needs_input:sku")
        if not qty:
            self._system_reply(gs, email, action, "Quantity is unknown for this request; please include 'qty: N'.",
                               now=now)
            return _Outcome("needs_input", "needs_input:quantity")
        qty = int(qty)
        unit = round(d.unit_price if d.unit_price is not None else d.total / qty, 2)  # type: ignore[operator]
        total = round(unit * qty, 2)
        rules = self.d.rules.bridge
        validity = min(d.validity_hours or rules.pm_quote_default_validity_hours, rules.pm_quote_max_validity_hours)
        issued_at = now.replace(microsecond=0)
        quote = Quote(quote_id=next_id(gs, Quote, "quote_id", f"Q-{issued_at.year}-", 4, 1001),
                      client_hash=action.client_hash, sku=product.sku, quantity=qty, unit_price_usd=unit,
                      total_usd=total, source=QuoteSource.PRICING_MANAGER, status=QuoteStatus.ISSUED, signature="",
                      email_thread_id=email.thread_id, created_at=issued_at,
                      valid_until=issued_at + timedelta(hours=validity))
        quote.signature = sign_payload(quote.signing_fields())  # HMAC: Course's anti-fraud check verifies it
        gs.add(quote)
        self._resolve(gs, action, now, quote_id=quote.quote_id, unit_price_usd=unit, validity_hours=validity)
        capped = " (validity capped at the policy maximum)" if d.validity_hours and d.validity_hours > validity else ""
        self._system_reply(gs, email, action, f"Signed quote {quote.quote_id} issued to client {action.client_hash}: "
                           f"{qty} x {product.sku} at USD {unit:,.2f} (total USD {total:,.2f}), valid {validity} h"
                           f"{capped}.", now=now)
        name = f"{product.brand} {product.model}"
        text = t("pm_quote_intro", lang) + "\n" + t(
            "quote_issued", lang, quote_id=quote.quote_id, qty=qty, product=name, unit=f"{unit:,.2f}",
            total=f"{total:,.2f}", valid_until=as_utc(quote.valid_until).strftime("%Y-%m-%d %H:%M"))
        qid = quote.quote_id

        def update(values: dict[str, Any]) -> dict[str, Any]:
            out = _drop_pending(email.thread_id)(values)
            out["last_quote_id"] = qid  # "confirm" in the chat now converts this quote (Course)
            return out

        return _Outcome("processed", f"quote_issued:{qid}", text, "quote_issued", state_update=update)

    # ------------------------------------------------------------------ #
    # COURSE - Stock / Sales / Procurement
    # ------------------------------------------------------------------ #
    def _course(self, gs, email, action, payload, now) -> _Outcome:
        # Order progress may continue after the action is RESOLVED (ready -> dispatched -> delivered);
        # idempotency comes from the order's own state machine below.
        guard = self._guard_common(gs, email, action, now, {"stock", "sales", "procurement"}, allow_terminal=True)
        if guard:
            return guard
        role = self._sender_role(email.sender)
        lang = payload.get("language") or "en"
        order = gs.get(DraftOrder, payload.get("order_id")) if payload.get("order_id") else None
        if order is None or order.status is OrderStatus.CANCELLED or action.status is ActionStatus.CANCELLED:
            self._system_reply(gs, email, action, "This order was cancelled; nothing was changed and the client was "
                               "not messaged. Please stop preparation.", now=now)
            return _Outcome("ignored", "ignored:order_cancelled")
        d = parse_stock_reply(email.body)
        oid = order.order_id

        if d.event == "ready":
            if role != "stock":
                self._system_reply(gs, email, action, "Only the Stock team can confirm an order is ready. Client not "
                                   "informed.", now=now)
                return _Outcome("rejected", "rejected:only_stock_confirms_ready")
            if order.stock_confirmed:
                return _Outcome("ignored", "ignored:already_ready")
            order.stock_confirmed, order.stock_confirmed_at = True, now
            order.status, order.updated_at = OrderStatus.READY_CONFIRMED, now
            gs.add(order)
            self._resolve(gs, action, now, ready_at=now.isoformat())
            return _Outcome("processed", f"order_ready:{oid}", t("order_ready", lang, order_id=oid), "order_ready",
                            state_update=lambda v: {})

        if d.event in ("dispatched", "delivered"):
            if not order.stock_confirmed:
                if role != "stock":
                    self._system_reply(gs, email, action, "Stock has not confirmed this order yet, so dispatch/delivery "
                                       "cannot be announced to the client. Stock team: please confirm readiness first.",
                                       to=[email.sender, self.d.staff.email_for("stock")], now=now)
                    return _Outcome("rejected", "rejected:needs_stock_confirmation")
                order.stock_confirmed, order.stock_confirmed_at = True, now  # Stock shipping it implies ready
            if d.event == "delivered":
                if order.status is OrderStatus.DELIVERED:
                    return _Outcome("ignored", "ignored:already_delivered")
                order.status = OrderStatus.DELIVERED
                key, kind = "order_delivered", "order_delivered"
            else:
                if action.get_payload().get("dispatched_at") or order.status is OrderStatus.DELIVERED:
                    return _Outcome("ignored", "ignored:already_dispatched")
                order.status = OrderStatus.READY_CONFIRMED
                key, kind = "order_dispatched", "order_dispatched"
            order.updated_at = now
            gs.add(order)
            if action.status in TERMINAL:
                action.set_payload({**action.get_payload(), f"{d.event}_at": now.isoformat()})
                gs.add(action)
            else:
                self._resolve(gs, action, now, **{f"{d.event}_at": now.isoformat()})
            return _Outcome("processed", f"{kind}:{oid}", t(key, lang, order_id=oid), kind, state_update=lambda v: {})

        if action.status in TERMINAL or order.stock_confirmed:
            return _Outcome("ignored", "ignored:order_already_ready")
        if d.event == "delayed" and d.eta_days:
            order.expected_eta, order.updated_at = now + timedelta(days=d.eta_days), now
            gs.add(order)
            action.set_payload({**payload, "expected_eta": order.expected_eta.isoformat(), "eta_check_sent": False})
            self._renew(action, now)
            gs.add(action)
            eta = as_utc(order.expected_eta).strftime("%Y-%m-%d")
            return _Outcome("processed", f"order_delayed:{oid}:{d.eta_days}d", t("order_delayed", lang, order_id=oid,
                            eta=eta), "order_delayed", state_update=lambda v: {})
        self._renew(action, now, reset_reminders=False)
        gs.add(action)
        return _Outcome("processed", "noted:no_client_update")

    # ------------------------------------------------------------------ #
    # DOCK - technician
    # ------------------------------------------------------------------ #
    def _dock(self, gs, email, action, payload, now) -> _Outcome:
        guard = self._guard_common(gs, email, action, now, {"technician"}, allow_terminal=True)
        if guard:
            return guard
        ticket = gs.get(Ticket, payload.get("ticket_id")) if payload.get("ticket_id") else None
        if ticket is None or action.status is ActionStatus.CANCELLED or \
                ticket.status in (TicketStatus.RESOLVED, TicketStatus.CLOSED):
            self._system_reply(gs, email, action, "This ticket is already closed; your reply was recorded but the "
                               "client was not messaged.", now=now)
            return _Outcome("ignored", "ignored:ticket_closed")
        if ticket.assigned_tech_email and email.sender.lower() != ticket.assigned_tech_email.lower():
            self._system_reply(gs, email, action, f"Only the assigned technician ({ticket.assigned_tech_email}) can "
                               "update this ticket. Nothing was changed.", now=now)
            return _Outcome("rejected", "rejected:not_assigned_technician")
        d = parse_tech_reply(email.body)
        update = d.client_text or _STATUS_PHRASE[d.status]
        if d.eta_days and str(d.eta_days) not in update:
            update += f" (estimated {d.eta_days} days)"
        ticket.status = d.status
        ticket.rma_authorized = ticket.rma_authorized or d.rma_authorized  # only ever set by a technician email
        ticket.last_tech_update, ticket.updated_at = update, now
        gs.add(ticket)
        if d.final:
            self._resolve(gs, action, now, final_status=d.status.value)
        else:  # repair continues: expect the next update within a fresh SLA window
            action.set_payload({**payload, "last_status": d.status.value})
            self._renew(action, now)
            gs.add(action)
        lang = payload.get("language") or "en"
        suffix = ":internal_notes_stripped" if d.stripped_internal else ""
        return _Outcome("processed", f"ticket_update:{ticket.ticket_id}:{d.status.value}{suffix}",
                        t("ticket_status_update", lang, ticket_id=ticket.ticket_id, update=update), "ticket_update",
                        state_update=lambda v: {})

    # ------------------------------------------------------------------ #
    # ATLAS - CS Lead on a human handoff
    # ------------------------------------------------------------------ #
    def _atlas(self, gs, email, action, payload, now) -> _Outcome:
        guard = self._guard_common(gs, email, action, now, {"cs_lead", "management"}, allow_terminal=True)
        if guard:
            return guard
        text = strip_quoted(email.body)
        relay = " ".join(m.group(1).strip() for m in re.finditer(r"(?im)^\s*client\s*:\s*(.+)$", text))
        unlock = bool(re.search(r"(?i)\b(unlock|hand\s*back\s*to\s*(?:the\s*)?ai|resume\s*ai)\b", text))
        result = []
        if action.status not in TERMINAL:
            self._resolve(gs, action, now, acknowledged_by=email.sender)
            result.append("handoff_acknowledged")
        sid = payload.get("session_id")
        if unlock and sid:
            sess = gs.get(ClientSession, sid)
            if sess is not None and sess.ai_locked:
                sess.ai_locked, sess.lock_reason, sess.active_agent = False, None, AgentName.ATLAS
                sess.updated_at = now
                gs.add(sess)
                result.append("session_unlocked")
        if not result and not relay:
            return _Outcome("ignored", "ignored:action_resolved")
        if relay:
            result.append("relayed_to_client")
        upd = (lambda v: {"ai_locked": False, "lock_reason": None, "active_agent": AgentName.ATLAS.value}) \
            if "session_unlocked" in result else (lambda v: {})
        return _Outcome("processed", "+".join(result), relay[:1000] or None, "human_message" if relay else None,
                        notify_agent=AgentName.HUMAN, state_update=upd if (relay or unlock) else None)

    # ------------------------------------------------------------------ #
    def _mirror_to_graph(self, session_id: Optional[str], agent: AgentName, res: _Outcome) -> None:
        if not (self.assistant and session_id):
            return
        try:
            who = (res.notify_agent or agent).value
            self.assistant.post_agent_message(session_id, who, res.client_text, res.state_update)
        except Exception:  # noqa: BLE001 - the notification row is the source of truth; mirroring is best effort
            log.exception("could not mirror wake-up message into LangGraph thread %s", session_id)


def _re(subject: str) -> str:
    return subject if subject.lower().startswith("re:") else f"Re: {subject}"


def _drop_pending(thread_id: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Remove the answered Track-B request from Bridge's duplicate-suppression list."""

    def update(values: dict[str, Any]) -> dict[str, Any]:
        slots = dict(values.get("bridge_slots") or {})
        slots["pending"] = [p for p in slots.get("pending", []) if p.get("thread") != thread_id]
        return {"bridge_slots": slots}

    return update


__all__ = ["StaffReplyProcessor", "WakeResult", "AGENT_FOR_ACTION"]
