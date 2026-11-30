"""BRIDGE - stock checks & quotations (tables: products_inventory, hot_models, quotes, pending_actions).

Workflow:
1. Resolve the product against ``products_inventory`` (deterministic matcher; asks
   at most ``bridge.max_clarifying_questions`` clarifications).
2. Require ``quantity`` and ``urgency`` (asks for the missing ones first).
3. Track A (autonomous): active ``hot_models`` row AND qty <= max_autoquote_qty AND
   qty <= stock AND no discount/installation/proforma request -> HMAC-signed row in
   ``quotes`` with the fixed price, valid ``bridge.hot_quote_validity_hours``.
4. Track B (human-in-the-loop): anything else -> internal email (Pricing Manager,
   CC Procurement; Procurement first for pure stock shortages) + WAITING_INTERNAL
   ``pending_actions`` row; the client is told the quote is being finalized and
   receives NO numbers until a human replies on that thread (Phase 4).

Bridge never invents prices and never exposes ``supplier_cost_usd``.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Optional

from agents.deps import AgentDeps
from agents.i18n import t
from agents.language import extract_bare_number
from agents.schemas import Entities, Intent, Language, Route
from agents.tools import (
    AgentDB,
    ProductView,
    hot_model_for,
    load_products,
    categories_in,
    match_product,
    next_id,
    open_internal_thread,
)
from core.models import ActionType, AgentName, Quote, QuoteSource, QuoteStatus
from core.security import sign_payload


def _money(x: float) -> str:
    return f"{x:,.2f}"


class Bridge:
    name = AgentName.BRIDGE

    def __init__(self, deps: AgentDeps):
        self.d = deps
        self.db = AgentDB(deps.engine, "bridge")

    def __call__(self, state: dict[str, Any]) -> dict[str, Any]:
        triage = state.get("triage") or {}
        lang = Language(state.get("language") or triage.get("language") or "en")
        ents = Entities.model_validate(triage.get("entities") or {})
        intent = Intent(triage.get("intent", Intent.PRICE_QUOTE.value))
        text = state.get("turn_text", "")
        rules = self.d.rules.bridge
        slots: dict[str, Any] = dict(state.get("bridge_slots") or {})
        awaiting = list(slots.get("awaiting") or [])
        actions: list[str] = list(state.get("actions") or [])
        handed_over = state.get("handoff_to") == "bridge" and state.get("reply")
        prefix = state["reply"] + "\n\n" if handed_over else ""

        # -- merge slots ------------------------------------------------------
        if ents.product_query and (not slots.get("sku") or "product" in awaiting or self._mentions_new_product(ents, slots)):
            slots["product_query"] = ents.product_query
            slots.pop("sku", None)
        qty = ents.quantity or (extract_bare_number(text) if "quantity" in awaiting else None)
        if qty:
            slots["quantity"] = qty
        if ents.urgency:
            slots["urgency"] = ents.urgency.value
        for flag in ("wants_discount", "wants_installation", "wants_proforma_or_credit"):
            slots[flag] = bool(slots.get(flag)) or bool(getattr(ents, flag))

        with self.db.session() as gs:
            products = load_products(gs)
            product: Optional[ProductView] = next((p for p in products if p.sku == slots.get("sku")), None)
            if product is None:
                is_kit = len(categories_in(slots.get("product_query"))) >= 2 or " kit" in f" {slots.get('product_query') or ''}"
                if is_kit:
                    slots["is_kit"] = True
                match = match_product(products, None if is_kit else slots.get("product_query"))
                if match.resolved:
                    product = match.product
                    slots["sku"] = product.sku
                    slots["category"] = product.category
                elif match.category:
                    slots["category"] = match.category
                needs_human = slots.get("is_kit") or any(
                    slots.get(f) for f in ("wants_discount", "wants_installation", "wants_proforma_or_credit"))
                clarifications = int(slots.get("clarifications", 0))
                if product is None and slots.get("product_query") and (needs_human or clarifications >= rules.max_clarifying_questions):
                    # Custom kit / unresolvable item: collect qty + urgency, then hand to the Pricing Manager.
                    missing = [s for s in ("quantity", "urgency") if not slots.get(s)]
                    if missing:
                        slots["awaiting"] = missing
                        key = "ask_qty_urgency" if len(missing) == 2 else ("ask_qty" if missing == ["quantity"] else "ask_urgency")
                        return self._reply(state, slots, prefix + t(key, lang, product=slots["product_query"]),
                                           actions + [f"ask:{'+'.join(missing)}"])
                    return self._escalate(gs, state, slots, None, lang, actions, prefix,
                                          reasons=["custom_or_unresolved_product"] + self._flag_reasons(slots))
                if product is None:
                    slots["clarifications"] = clarifications + 1
                    if match.options and clarifications < rules.max_clarifying_questions:
                        slots["awaiting"] = ["product"]
                        names = "; ".join(p.display_name for p in match.options)
                        return self._reply(state, slots, prefix + t("ask_options", lang, options=names), actions + ["ask:product"])
                    slots["awaiting"] = ["product"]
                    return self._reply(state, slots, prefix + t("ask_product", lang), actions + ["ask:product"])

            # -- stock check only ------------------------------------------------
            stock_line = ""
            if intent is Intent.STOCK_CHECK and not slots.get("quantity"):
                stock_line = (t("stock_yes", lang, product=product.display_name) if product.stock_qty > 0
                              else t("stock_no", lang, product=product.display_name, days=product.lead_time_days)) + " "
                actions.append(f"stock_check:{product.sku}")

            # -- required slots ---------------------------------------------------
            missing = [s for s in ("quantity", "urgency") if not slots.get(s)]
            if missing:
                slots["awaiting"] = missing
                key = "ask_qty_urgency" if len(missing) == 2 else ("ask_qty" if missing == ["quantity"] else "ask_urgency")
                msg = stock_line + t(key, lang, product=product.display_name)
                return self._reply(state, slots, prefix + msg, actions + [f"ask:{'+'.join(missing)}"])

            # -- decide track -----------------------------------------------------
            today = self.d.clock().date()
            hot = hot_model_for(gs, product.sku, today)
            qty = int(slots["quantity"])
            reasons: list[str] = []
            if hot is None:
                reasons.append("not_hot_model")
            elif qty > (hot.max_autoquote_qty or rules.default_max_autoquote_qty):
                reasons.append("quantity_above_autoquote_cap")
            if qty > product.stock_qty:
                reasons.append("quantity_above_stock")
            reasons += self._flag_reasons(slots)
            if reasons:
                return self._escalate(gs, state, slots, product, lang, actions, prefix, reasons)
            return self._autoquote(gs, state, slots, product, hot.fixed_price_usd, qty, lang, actions, prefix)

    # ------------------------------------------------------------------ #
    @staticmethod
    def _flag_reasons(slots: dict[str, Any]) -> list[str]:
        out = ["custom_build_or_site_kit"] if slots.get("is_kit") else []
        if slots.get("wants_discount"):
            out.append("b2b_or_wholesale_discount")
        if slots.get("wants_installation"):
            out.append("installation_or_labour")
        if slots.get("wants_proforma_or_credit"):
            out.append("tender_proforma_or_credit_terms")
        return out

    @staticmethod
    def _mentions_new_product(ents: Entities, slots: dict[str, Any]) -> bool:
        q = (ents.product_query or "").lower()
        return bool(q) and q != (slots.get("product_query") or "").lower() and any(c.isdigit() for c in q) and len(q) > 3

    def _autoquote(self, gs, state, slots, product: ProductView, unit: float, qty: int, lang, actions, prefix):
        now = self.d.clock().replace(microsecond=0)
        quote_id = next_id(gs, Quote, "quote_id", f"Q-{now.year}-", 4, 1001)
        quote = Quote(
            quote_id=quote_id, client_hash=state["client_hash"], sku=product.sku, quantity=qty,
            unit_price_usd=round(unit, 2), total_usd=round(unit * qty, 2), source=QuoteSource.HOT_MODEL,
            status=QuoteStatus.ISSUED, signature="", created_at=now,
            valid_until=now + timedelta(hours=self.d.rules.bridge.hot_quote_validity_hours),
        )
        quote.signature = sign_payload(quote.signing_fields())
        gs.add(quote)
        msg = t("quote_issued", lang, quote_id=quote_id, qty=qty, product=product.display_name,
                unit=_money(quote.unit_price_usd), total=_money(quote.total_usd),
                valid_until=quote.valid_until.strftime("%Y-%m-%d %H:%M"))
        new_slots = {"pending": slots.get("pending", [])}
        out = self._reply(state, new_slots, prefix + msg, actions + [f"quote_issued:{quote_id}"])
        out["last_quote_id"] = quote_id
        return out

    def _escalate(self, gs, state, slots, product: Optional[ProductView], lang, actions, prefix, reasons: list[str]):
        qty = slots.get("quantity")
        label = product.display_name if product else (slots.get("product_query") or "requested items")[:80]
        key = f"{product.sku if product else label}|{qty}"
        pending = list(slots.get("pending", []))
        if any(p.get("key") == key for p in pending):
            return self._reply(state, {"pending": pending}, prefix + t("quote_already_pending", lang), actions + ["quote_already_pending"])
        dept = "procurement" if reasons == ["quantity_above_stock"] else "pricing_manager"
        stock_info = (f"in stock: {product.stock_qty} | lead time: {product.lead_time_days} days" if product
                      else "product not resolved to a single SKU")
        recent = "\n".join(f"  {h.get('role')}: {h.get('text')}" for h in (state.get("history") or [])[-4:])
        body = (
            f"Quote request from client {state['client_hash']} (masked).\n"
            f"Item: {label}" + (f" [{product.sku}, {product.category}]" if product else "") + "\n"
            f"Quantity: {qty or 'not specified'} | Urgency: {slots.get('urgency') or 'not specified'}\n"
            f"Stock: {stock_info}\nEscalation reasons: {', '.join(reasons)}\n\n"
            f"Recent conversation (masked):\n{recent or '  (none)'}\n  client: {state.get('turn_text', '')}\n\n"
            "Please reply on this thread with the approved unit price, total and validity (max "
            f"{self.d.rules.bridge.pm_quote_max_validity_hours} h). The client will not receive any number before your reply."
        )
        action = open_internal_thread(
            gs, bus=self.d.bus, staff=self.d.staff, rules=self.d.rules, agent=AgentName.BRIDGE,
            action_type=ActionType.QUOTE_APPROVAL, client_hash=state["client_hash"],
            subject=f"[QUOTE] {label} x{qty or '?'} - {state['client_hash']}", body=body,
            payload={"sku": product.sku if product else None, "item": label, "quantity": qty,
                     "urgency": slots.get("urgency"), "reasons": reasons, "session_id": state.get("session_id"),
                     "language": lang.value, "category": product.category if product else slots.get("category")},
            waiting_on_dept=dept, now=self.d.clock(), demo_fast=self.d.demo_fast_sla,
        )
        pending.append({"key": key, "thread": action.email_thread_id})
        msg = t("quote_pending", lang, product=label, qty=qty or "?")
        return self._reply(state, {"pending": pending}, prefix + msg,
                           actions + [f"escalated:{dept}:{action.email_thread_id}", "reasons:" + ",".join(reasons)])

    @staticmethod
    def _reply(state, slots, text: str, actions: list[str]) -> dict[str, Any]:
        return {"bridge_slots": slots, "reply": text, "actions": actions, "route": Route.BRIDGE.value,
                "active_agent": AgentName.BRIDGE.value, "handoff_to": None}
