"""COURSE - accepted quote -> draft order, order status & cancellation.

Tables: quotes, draft_orders, products_inventory (lead time only), pending_actions.

* Anti-fraud quote check (``verify_quote``): exists, issued to THIS client, HMAC
  signature valid (any altered price/qty/client/expiry fails), ``valid_until`` in
  the future in UTC (catches expired quotes even when status still says ISSUED),
  status ISSUED/ACCEPTED, and any price the client claims must match. Any failure
  -> rejected and rerouted to Bridge to re-price from scratch.
* Verified -> ``draft_orders`` row + quote CONVERTED + internal email to Stock (CC
  Procurement & Sales) + WAITING_INTERNAL ``pending_actions`` with the ETA.
* NEVER says an order is ready unless ``stock_confirmed`` is set (only a Stock-team
  email reply sets it - Phase 4). When the ETA has passed without confirmation,
  a status request triggers a "is it ready?" email on the order thread.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Optional

from sqlmodel import select

from agents.deps import AgentDeps
from agents.i18n import t
from agents.schemas import Entities, Intent, Language, Route
from agents.tools import AgentDB, GuardedSession, as_utc, email_on_thread, next_id, open_internal_thread
from core.models import (
    ActionStatus,
    ActionType,
    AgentName,
    DraftOrder,
    OrderStatus,
    PendingAction,
    ProductInventory,
    Quote,
    QuoteStatus,
)
from core.security import verify_signature

REASON_TEXT = {
    "not_found": {"en": "reference not found", "fr": "référence introuvable", "arabizi": "l ra2em mish mawjoud", "ar": "الرقم مش موجود"},
    "client_mismatch": {"en": "not issued to this account", "fr": "non émis pour ce compte", "arabizi": "mish msajjal 3a esmak", "ar": "مش مسجّل عحسابك"},
    "bad_signature": {"en": "details don't match our records", "fr": "les détails ne correspondent pas à nos registres", "arabizi": "l tafasil ma bteshbah l sejell taba3na", "ar": "التفاصيل ما بتطابق سجلاتنا"},
    "expired": {"en": "it has expired", "fr": "il a expiré", "arabizi": "khalsit l mudde taba3o", "ar": "انتهت صلاحيته"},
    "inactive": {"en": "it is no longer active", "fr": "il n'est plus actif", "arabizi": "ma ba2a fa3al", "ar": "ما بقى فعّال"},
    "price_mismatch": {"en": "the price doesn't match the official quote", "fr": "le prix ne correspond pas au devis officiel", "arabizi": "l si3r ma byetaba2 ma3 l devis l rasmi", "ar": "السعر ما بيطابق العرض الرسمي"},
}


@dataclass
class QuoteCheck:
    ok: bool
    reason: Optional[str]
    quote: Optional[Quote]


def verify_quote(gs: GuardedSession, quote_id: Optional[str], client_hash: str, now,
                 claimed_unit_price: Optional[float] = None) -> QuoteCheck:
    if not quote_id:
        return QuoteCheck(False, "not_found", None)
    q = gs.get(Quote, quote_id.upper())
    if q is None:
        return QuoteCheck(False, "not_found", None)
    if q.client_hash != client_hash:
        return QuoteCheck(False, "client_mismatch", None)  # never leak another client's quote
    if not verify_signature(q.signing_fields(), q.signature):
        return QuoteCheck(False, "bad_signature", q)
    if as_utc(q.valid_until) <= as_utc(now):
        return QuoteCheck(False, "expired", q)
    if q.status not in (QuoteStatus.ISSUED, QuoteStatus.ACCEPTED):
        return QuoteCheck(False, "inactive", q)
    if claimed_unit_price is not None and abs(claimed_unit_price - q.unit_price_usd) > 0.005 \
            and abs(claimed_unit_price - q.total_usd) > 0.005:
        return QuoteCheck(False, "price_mismatch", q)
    return QuoteCheck(True, None, q)


def _fmt(dt) -> str:
    return as_utc(dt).strftime("%Y-%m-%d") if dt else "TBD"


class Course:
    name = AgentName.COURSE

    def __init__(self, deps: AgentDeps):
        self.d = deps
        self.db = AgentDB(deps.engine, "course")

    def __call__(self, state: dict[str, Any]) -> dict[str, Any]:
        triage = state.get("triage") or {}
        lang = Language(state.get("language") or triage.get("language") or "en")
        ents = Entities.model_validate(triage.get("entities") or {})
        intent = Intent(triage.get("intent", Intent.ORDER_STATUS.value))
        client = state["client_hash"]
        actions = list(state.get("actions") or [])
        now = self.d.clock()

        with self.db.session() as gs:
            if intent is Intent.ORDER_CANCEL:
                return self._cancel(gs, state, ents, lang, actions)

            quote_id = ents.quote_id or (state.get("last_quote_id") if intent is Intent.ORDER_ACCEPT else None)
            if (intent is Intent.ORDER_STATUS and not quote_id) or ents.order_id:
                return self._status(gs, state, ents, lang, actions)
            if not quote_id:
                return self._reply(lang, t("ask_quote_id", lang), actions + ["ask:quote_id"])

            existing = gs.exec(select(DraftOrder).where(DraftOrder.quote_id == quote_id.upper(),
                                                        DraftOrder.client_hash == client)).first()
            if existing:
                return self._status(gs, state, ents.model_copy(update={"order_id": existing.order_id}), lang, actions)

            check = verify_quote(gs, quote_id, client, now, ents.claimed_unit_price_usd)
            if not check.ok:
                return self._reject(state, quote_id, check.reason, ents, lang, actions, check.quote)
            if intent is Intent.ORDER_STATUS:
                return self._reply(lang, t("quote_valid", lang, quote_id=check.quote.quote_id,
                                           valid_until=as_utc(check.quote.valid_until).strftime("%Y-%m-%d %H:%M")),
                                   actions + [f"quote_verified:{check.quote.quote_id}"])
            return self._create_order(gs, state, check.quote, lang, actions)

    # ------------------------------------------------------------------ #
    def _reject(self, state, quote_id: str, reason: str, ents: Entities, lang: Language, actions: list[str],
                quote: Optional[Quote] = None):
        reason_txt = REASON_TEXT[reason].get(lang.value, REASON_TEXT[reason]["en"])
        msg = t("quote_rejected", lang, quote_id=quote_id.upper(), reason=reason_txt)
        bridge_slots: dict[str, Any] = {"pending": (state.get("bridge_slots") or {}).get("pending", [])}
        if quote is not None:  # the client's own (expired/altered/inactive) quote: re-price the same item from scratch
            bridge_slots.update({"sku": quote.sku, "quantity": quote.quantity})
        elif ents.product_query:
            bridge_slots["product_query"] = ents.product_query
        out = self._reply(lang, msg, actions + [f"quote_rejected:{quote_id.upper()}:{reason}", "reroute:bridge"])
        out.update({"handoff_to": "bridge", "bridge_slots": bridge_slots, "last_quote_id": None})
        return out

    def _create_order(self, gs: GuardedSession, state, quote: Quote, lang: Language, actions: list[str]):
        now = self.d.clock().replace(microsecond=0)
        product = gs.get(ProductInventory, quote.sku)
        in_stock = product is not None and product.stock_qty >= quote.quantity
        eta = now + timedelta(days=1 if in_stock else (product.lead_time_days if product else 7))
        order_id = next_id(gs, DraftOrder, "order_id", f"SO-{now.year}-", 4, 301)
        name = f"{product.brand} {product.model}" if product else quote.sku
        body = (
            f"New draft order {order_id} from verified quote {quote.quote_id} (client {quote.client_hash}, masked).\n"
            f"Item: {name} [{quote.sku}] x{quote.quantity}\n"
            f"Stock at order time: {'available' if in_stock else 'SHORT - procurement needed'}"
            f"{'' if in_stock or not product else f' (lead time {product.lead_time_days} days)'}\n"
            f"Expected readiness (estimate): {_fmt(eta)}\n\n"
            "Stock team: please prepare and REPLY ON THIS THREAD when the order is ready for pickup/delivery.\n"
            "The client will not be told it is ready before your confirmation."
        )
        action = open_internal_thread(
            gs, bus=self.d.bus, staff=self.d.staff, rules=self.d.rules, agent=AgentName.COURSE,
            action_type=ActionType.ORDER_PREPARATION, client_hash=quote.client_hash,
            subject=f"[ORDER] {order_id} - {name} x{quote.quantity}", body=body,
            payload={"order_id": order_id, "quote_id": quote.quote_id, "sku": quote.sku, "quantity": quote.quantity,
                     "expected_eta": eta.isoformat(), "in_stock": in_stock, "session_id": state.get("session_id"),
                     "language": lang.value, "product": name},
            now=now, demo_fast=self.d.demo_fast_sla,
        )
        quote.status = QuoteStatus.CONVERTED
        gs.add(quote)
        gs.add(DraftOrder(order_id=order_id, quote_id=quote.quote_id, client_hash=quote.client_hash,
                          status=OrderStatus.SENT_TO_TEAMS, expected_eta=eta, email_thread_id=action.email_thread_id,
                          created_at=now, updated_at=now))
        msg = t("order_created", lang, order_id=order_id, quote_id=quote.quote_id, eta=_fmt(eta))
        out = self._reply(lang, msg, actions + [f"order_created:{order_id}", f"email:stock:{action.email_thread_id}"])
        out["last_quote_id"] = None
        return out

    def _find_order(self, gs: GuardedSession, client: str, ents: Entities) -> Optional[DraftOrder]:
        if ents.order_id:
            o = gs.get(DraftOrder, ents.order_id.upper())
            return o if o is not None and o.client_hash == client else None
        stmt = select(DraftOrder).where(DraftOrder.client_hash == client)
        if ents.quote_id:
            stmt = stmt.where(DraftOrder.quote_id == ents.quote_id.upper())
        orders = gs.exec(stmt).all()
        return max(orders, key=lambda o: as_utc(o.created_at)) if orders else None

    def _status(self, gs: GuardedSession, state, ents: Entities, lang: Language, actions: list[str]):
        order = self._find_order(gs, state["client_hash"], ents)
        if order is None:
            return self._reply(lang, t("order_not_found", lang), actions + ["order_not_found"])
        if order.status is OrderStatus.READY_CONFIRMED and order.stock_confirmed:
            return self._reply(lang, t("order_ready", lang, order_id=order.order_id), actions + [f"order_ready:{order.order_id}"])
        if order.status in (OrderStatus.DRAFT, OrderStatus.SENT_TO_TEAMS, OrderStatus.READY_CONFIRMED):
            extra = []
            if order.expected_eta and as_utc(order.expected_eta) <= as_utc(self.d.clock()) and order.email_thread_id:
                stock = self.d.staff.email_for("stock")
                email_on_thread(self.d.bus, order.email_thread_id, [stock], [self.d.staff.email_for("sales")],
                                f"[ORDER] {order.order_id} - ETA reached, is it ready?",
                                f"Client {order.client_hash} asked for an update; the estimated date has passed. "
                                "Please confirm on this thread whether the order is ready.",
                                order.client_hash, ActionType.ORDER_PREPARATION.value, gs=gs,
                                ref_type="order", ref_id=order.order_id, session_id=state.get("session_id"))
                extra.append(f"email:stock_eta_check:{order.email_thread_id}")
            msg = t("order_preparing", lang, order_id=order.order_id, eta=_fmt(order.expected_eta))
            return self._reply(lang, msg, actions + [f"order_status:{order.order_id}:{order.status.value}"] + extra)
        return self._reply(lang, t("order_status_generic", lang, order_id=order.order_id, status=order.status.value.lower()),
                           actions + [f"order_status:{order.order_id}:{order.status.value}"])

    def _cancel(self, gs: GuardedSession, state, ents: Entities, lang: Language, actions: list[str]):
        order = self._find_order(gs, state["client_hash"], ents)
        if order is None:
            return self._reply(lang, t("order_not_found", lang), actions + ["order_not_found"])
        sales, stock = self.d.staff.email_for("sales"), self.d.staff.email_for("stock")
        if order.status in (OrderStatus.DRAFT, OrderStatus.SENT_TO_TEAMS):
            order.status, order.updated_at = OrderStatus.CANCELLED, self.d.clock()
            gs.add(order)
            quote = gs.get(Quote, order.quote_id)
            if quote is not None:
                quote.status = QuoteStatus.CANCELLED
                gs.add(quote)
            for pa in gs.exec(select(PendingAction).where(PendingAction.email_thread_id == order.email_thread_id,
                                                          PendingAction.status == ActionStatus.WAITING_INTERNAL)).all():
                pa.status, pa.resolved_at = ActionStatus.CANCELLED, self.d.clock()
                gs.add(pa)
            if order.email_thread_id:
                email_on_thread(self.d.bus, order.email_thread_id, [stock], [sales, self.d.staff.email_for("procurement")],
                                f"[ORDER] {order.order_id} CANCELLED by client",
                                f"Client {order.client_hash} cancelled order {order.order_id}. Please stop preparation.",
                                order.client_hash, ActionType.ORDER_PREPARATION.value, gs=gs,
                                ref_type="order", ref_id=order.order_id, session_id=state.get("session_id"))
            return self._reply(lang, t("order_cancelled", lang, order_id=order.order_id), actions + [f"order_cancelled:{order.order_id}"])
        if order.email_thread_id:
            email_on_thread(self.d.bus, order.email_thread_id, [sales], [stock],
                            f"[ORDER] {order.order_id} - cancellation requested ({order.status.value})",
                            f"Client {order.client_hash} asked to cancel order {order.order_id}, which is already "
                            f"{order.status.value}. Human decision required.", order.client_hash,
                            ActionType.ORDER_PREPARATION.value, gs=gs, ref_type="order", ref_id=order.order_id,
                            session_id=state.get("session_id"))
        return self._reply(lang, t("order_cancel_needs_human", lang, order_id=order.order_id, status=order.status.value.lower()),
                           actions + [f"cancel_needs_human:{order.order_id}"])

    @staticmethod
    def _reply(lang: Language, text: str, actions: list[str]) -> dict[str, Any]:
        return {"reply": text, "actions": actions, "route": Route.COURSE.value,
                "active_agent": AgentName.COURSE.value, "handoff_to": None}
