"""DOCK - troubleshooting intake, warranty lookup, tickets & technician routing.

Tables: products_warranty, tickets, products_inventory (category only), pending_actions.

1. First support turn: safe, non-invasive Tier-1 checks retrieved from the
   dock-scoped static RAG (``warranty_checklists.md`` section 2) for the device
   category - never "open the chassis" advice.
2. Collect model + serial number + symptoms (asks for whatever is missing).
3. Look up the serial in ``products_warranty`` (ownership checked against the
   client hash) and existing ``tickets``.
4. Open a ticket (WAITING_TECH), email the category technician from
   ``config/staff_directory.json`` with masked context + warranty lookup, and log
   a WAITING_INTERNAL ``pending_actions`` row.
5. Repair status / RMA / replacement are ONLY relayed from technician-written
   ``last_tech_update`` - Dock never invents them or authorizes an RMA.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from sqlmodel import select

from agents.deps import AgentDeps
from agents.i18n import t
from agents.language import extract_serial
from agents.schemas import Entities, Language, Route
from agents.tools import AgentDB, GuardedSession, as_utc, load_products, match_product, next_id, open_internal_thread
from core.models import ActionType, AgentName, ProductInventory, ProductWarranty, Ticket, TicketStatus

OPEN_TICKET_STATES = (TicketStatus.OPEN, TicketStatus.WAITING_TECH, TicketStatus.IN_REPAIR, TicketStatus.RMA_APPROVED)
_TIP_HEADINGS = {
    "UPS & Solar": "APC UPS",
    "Security": "Hikvision",
    "Laptops": "Laptops",
    "Servers": "Laptops",
    "Monitors": "Laptops",
    "Printers": "Printers",
}


def _looks_like_model(text: str, products) -> bool:
    """A usable model mention names a known brand or contains a model code (letters + digits)."""
    tokens = set(re.findall(r"[a-z0-9-]+", text.lower()))
    brands = {p.brand.lower() for p in products}
    return bool(tokens & brands) or any(re.search(r"\d", tk) and re.search(r"[a-z]", tk) for tk in tokens)


def extract_tips(context: str, category: Optional[str], limit: int = 2) -> list[str]:
    """Pull the category's bullet points from the 'Safe Tier-1 Pre-Checks' policy chunk."""
    heading = _TIP_HEADINGS.get(category or "")
    if not heading:
        return []
    lines = context.splitlines()
    tips: list[str] = []
    inside = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("* **"):
            if inside:
                break
            inside = heading.lower() in stripped.lower()
            continue
        if inside and stripped.startswith("*"):
            tip = re.sub(r"\*\*|\*|`", "", stripped).strip()
            if tip:
                tips.append(tip)
    return tips[:limit]


class Dock:
    name = AgentName.DOCK

    def __init__(self, deps: AgentDeps):
        self.d = deps
        self.db = AgentDB(deps.engine, "dock")

    def __call__(self, state: dict[str, Any]) -> dict[str, Any]:
        triage = state.get("triage") or {}
        lang = Language(state.get("language") or triage.get("language") or "en")
        ents = Entities.model_validate(triage.get("entities") or {})
        text = state.get("turn_text", "")
        client = state["client_hash"]
        slots: dict[str, Any] = dict(state.get("dock_slots") or {})
        awaiting = slots.get("awaiting") or []
        actions = list(state.get("actions") or [])

        serial = ents.serial_number or (extract_serial(text, allow_bare=True) if "serial" in awaiting else None)
        with self.db.session() as gs:
            # -- existing ticket status --------------------------------------------
            ticket = self._existing_ticket(gs, client, ents.ticket_id, serial)
            if ticket is not None:  # one open ticket per device: report its status, never duplicate
                return self._ticket_status(ticket, lang, slots, actions)

            # -- merge slots ----------------------------------------------------------
            products = load_products(gs)
            if serial:
                slots["serial"] = serial
            if ents.model and _looks_like_model(ents.model, products) and ("model" in awaiting or not slots.get("model")):
                slots["model"] = ents.model
            category_hint = match_product(products, ents.model or ents.product_query).category
            if category_hint and not slots.get("category"):
                slots["category"] = category_hint
            if ents.symptoms and ents.symptoms not in (slots.get("symptoms") or ""):
                slots["symptoms"] = "; ".join(filter(None, [slots.get("symptoms"), ents.symptoms]))[:500]
            elif "symptoms" in awaiting and not ents.symptoms and text.strip():
                slots["symptoms"] = text.strip()[:500]

            warranty = gs.get(ProductWarranty, slots["serial"]) if slots.get("serial") else None
            product = None
            if warranty is not None:
                product = next((p for p in products if p.sku == warranty.sku), None)
            if product is None and slots.get("model"):
                m = match_product(products, slots["model"])
                product = m.product
                slots["category"] = (product.category if product else m.category) or slots.get("category")
            if product is not None:
                slots["sku"], slots["category"] = product.sku, product.category
                slots["product_name"] = product.display_name

            # -- Tier-1 safe checks from scoped RAG (first support turn only) ----------
            tips_text = ""
            if not slots.get("tips_given"):
                tips = self._tier1_tips(triage.get("normalized_query_en") or text, slots.get("category"))
                if tips:
                    tips_text = t("dock_tips", lang, tips="\n".join(f"• {x}" for x in tips)) + "\n\n"
                    actions.append("rag:dock_tier1_tips")
                slots["tips_given"] = True

            # -- required intake ---------------------------------------------------------
            if not slots.get("serial"):
                slots["awaiting"] = ["serial", "model"] if not slots.get("model") else ["serial"]
                return self._reply(slots, tips_text + t("ask_serial", lang), actions + ["ask:serial"])
            if warranty is None and not slots.get("model"):
                slots["awaiting"] = ["model"]
                return self._reply(slots, tips_text + t("ask_model", lang), actions + ["ask:model"])
            if not slots.get("symptoms"):
                slots["awaiting"] = ["symptoms"]
                return self._reply(slots, tips_text + t("ask_symptoms", lang), actions + ["ask:symptoms"])

            return self._open_ticket(gs, state, slots, warranty, lang, actions, tips_text)

    # ------------------------------------------------------------------ #
    def _existing_ticket(self, gs: GuardedSession, client: str, ticket_id: Optional[str], serial: Optional[str]) -> Optional[Ticket]:
        if ticket_id:
            tk = gs.get(Ticket, ticket_id.upper())
            return tk if tk is not None and tk.client_hash == client else None
        if serial:
            rows = gs.exec(select(Ticket).where(Ticket.serial_number == serial, Ticket.client_hash == client)).all()
            open_rows = [r for r in rows if r.status in OPEN_TICKET_STATES]
            return max(open_rows, key=lambda r: as_utc(r.created_at)) if open_rows else None
        return None

    def _ticket_status(self, ticket: Ticket, lang: Language, slots, actions) -> dict[str, Any]:
        if ticket.last_tech_update:  # written only from a technician email
            msg = t("ticket_status_update", lang, ticket_id=ticket.ticket_id, update=ticket.last_tech_update)
        else:
            msg = t("ticket_status_waiting", lang, ticket_id=ticket.ticket_id)
        return self._reply({}, msg, actions + [f"ticket_status:{ticket.ticket_id}:{ticket.status.value}"])

    def _tier1_tips(self, query: str, category: Optional[str]) -> list[str]:
        q = f"safe tier-1 pre-checks non-invasive {query} {category or ''}"
        chunks = self.d.rag.retrieve(q, "dock", k=4)
        for c in chunks:
            if "Safe Tier-1" in c.section:
                return extract_tips(c.text, category)
        return []

    def _open_ticket(self, gs: GuardedSession, state, slots, warranty: Optional[ProductWarranty], lang, actions, tips_text):
        now = self.d.clock().replace(microsecond=0)
        client = state["client_hash"]
        category = slots.get("category")
        tech = self.d.staff.technician_for_category(category)
        if warranty is None:
            registry, registry_key = "NOT FOUND in GCS sales registry (possible gray-market unit - request invoice)", "registry_missing"
        elif warranty.client_hash != client:
            registry, registry_key = "FOUND but registered to a DIFFERENT client - verify proof of purchase", "registry_verify"
        else:
            in_w = warranty.warranty_end >= now.date()
            registry = (f"FOUND | purchased {warranty.purchase_date} | {warranty.warranty_months} months | ends "
                        f"{warranty.warranty_end} ({'IN' if in_w else 'OUT OF'} warranty)\n  coverage: {warranty.coverage_terms}"
                        f"\n  exclusions: {warranty.exclusions}\n  RMA policy: {warranty.rma_policy}")
            registry_key = "registry_found"
        sku = slots.get("sku") if slots.get("sku") and gs.get(ProductInventory, slots["sku"]) else None
        name = slots.get("product_name") or slots.get("model") or "device"
        ticket_id = next_id(gs, Ticket, "ticket_id", f"T-{now.year}-", 4, 501)
        recent = "\n".join(f"  {h.get('role')}: {h.get('text')}" for h in (state.get("history") or [])[-6:])
        body = (
            f"New support ticket {ticket_id} for client {client} (masked).\n"
            f"Device: {name}" + (f" [{sku}]" if sku else "") + f" | Category: {category or 'unknown'}\n"
            f"Serial: {slots['serial']}\nWarranty registry: {registry}\n"
            f"Reported symptoms: {slots.get('symptoms')}\n\n"
            f"Recent conversation (masked):\n{recent or '  (none)'}\n  client: {state.get('turn_text', '')}\n\n"
            "Please reply on this thread with your diagnosis / next step. The client will not be told any repair "
            "status, replacement or RMA decision before your reply."
        )
        action = open_internal_thread(
            gs, bus=self.d.bus, staff=self.d.staff, rules=self.d.rules, agent=AgentName.DOCK,
            action_type=ActionType.TECH_UPDATE, client_hash=client,
            subject=f"[TICKET] {ticket_id} - {name} S/N {slots['serial']}", body=body,
            payload={"ticket_id": ticket_id, "serial": slots["serial"], "sku": sku, "category": category,
                     "registry": registry_key, "session_id": state.get("session_id"), "language": lang.value,
                     "product": name},
            category=category, now=now, demo_fast=self.d.demo_fast_sla,
        )
        gs.add(Ticket(ticket_id=ticket_id, client_hash=client, serial_number=slots["serial"], sku=sku,
                      issue_summary=(slots.get("symptoms") or "")[:500], status=TicketStatus.WAITING_TECH,
                      assigned_tech_email=tech.email, email_thread_id=action.email_thread_id,
                      created_at=now, updated_at=now))
        msg = t("ticket_opened", lang, ticket_id=ticket_id, product=name, serial=slots["serial"],
                registry=t(registry_key, lang))
        return self._reply({}, tips_text + msg,
                           actions + [f"ticket_opened:{ticket_id}", f"email:technician:{tech.email}:{action.email_thread_id}"])

    @staticmethod
    def _reply(slots, text: str, actions: list[str]) -> dict[str, Any]:
        return {"dock_slots": slots, "reply": text, "actions": actions, "route": Route.DOCK.value,
                "active_agent": AgentName.DOCK.value, "handoff_to": None}
