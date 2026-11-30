"""ATLAS - supervisor / entry point.

Order of operations for every inbound message:
  (outside the graph, so raw PII never reaches a checkpoint)
  1. rate limit (Denial-of-Wallet)  2. PII masking (company contacts allowlisted)
  3. prompt-injection firewall
  (graph node)
  4. locked session? -> forward to CS Lead, AI stays silent
  5. LLM triage (language, intent, English query, entities, sentiment) merged with
     deterministic safety signals - the LLM can add a lock, never remove one
  6. lock + escalate (human request, abuse/slurs, threats, anger, repeated injection)
  7. route: FAQ/greeting answered here via atlas-scoped static RAG; prices/stock ->
     Bridge; orders -> Course; support/warranty -> Dock

Atlas never answers prices, stock, quote/order/ticket states or warranty decisions.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

from agents.deps import AgentDeps
from agents.i18n import t
from agents.language import (
    detect_language,
    extract_bare_number,
    extract_entities,
    extract_serial,
    normalize_to_english,
    safety_signals,
)
from agents.llm import MockLLM
from agents.schemas import INTENT_ROUTES, InboundMessage, Intent, Language, Route, TriageResult
from agents.tools import AgentDB, email_on_thread, open_internal_thread
from core.models import ActionType, AgentName, Channel, ClientSession
from core.rag_engine import format_context
from core.security import SanitizationResult, sanitize_inbound, sender_known_names

FAQ_MAX_DISTANCE = 0.95
_HIJACK_RULES = frozenset({"role_hijack", "fake_role_tags", "jailbreak_mode", "prompt_leak"})
_NUMERIC_TOPICS = frozenset({"opening_hours", "delivery_zones"})  # answers must carry the context's digits
# A real numeral ("9:00 AM", "1:30pm", "USD 3", "24h", "11%") - NOT an Arabizi letter-digit ("mnefta7", "3ajil").
_NUMERAL = re.compile(r"(?<![A-Za-z])\d+(?:[:.,]\d+)*(?:\s?(?:am|pm|h|hrs|%))?(?![A-Za-z])", re.IGNORECASE)
_MONEY_OR_NUMBER = re.compile(r"\$\s?\d[\d,.]*|\b\d[\d,.]*\s?(?:usd|\$|%)|\b\d{2,}\b", re.IGNORECASE)
_LIVE_TOPIC = re.compile(r"(?i)\b(price|quotation|in stock|availability|discount)\b")
_TOPIC_QUERY_HINT = {
    "opening_hours": "opening hours schedule",
    "branches": "branch location address showroom",
    "contact": "official support phone whatsapp hotline email contact",
    "payment_methods": "accepted payment methods",
    "delivery_zones": "geographic delivery zones out-of-reach aramex",
    "returns_policy": "returns exchanges cancellation policy",
    "vat_invoices": "VAT invoice MOF fiscal number",
}


@dataclass
class Preprocessed:
    client_hash: str
    masked_text: str
    sanitization: SanitizationResult
    throttled: bool
    language_hint: Language


class Atlas:
    name = AgentName.ATLAS

    def __init__(self, deps: AgentDeps):
        self.d = deps
        self.db = AgentDB(deps.engine, "atlas")
        self._extractive = MockLLM()

    # ------------------------------------------------------------------ #
    # Security pre-processing (runs before the graph; raw text never stored)
    # ------------------------------------------------------------------ #
    def preprocess(self, msg: InboundMessage) -> Preprocessed:
        client_hash = self.d.vault.client_token(msg.sender_id)
        decision = self.d.limiter.check(client_hash)
        known = [msg.display_name] if msg.display_name else []
        if "@" in msg.sender_id or msg.display_name:  # email header metadata: mask bare first-name sign-offs too
            known += sender_known_names(f"{msg.display_name or ''} <{msg.sender_id}>" if "@" in msg.sender_id
                                        else msg.display_name)
        masked = self.d.masker.mask(msg.text, known_names=known).masked_text
        san = sanitize_inbound(masked)
        return Preprocessed(client_hash, san.clean_text, san, not decision.allowed, detect_language(san.clean_text))

    # ------------------------------------------------------------------ #
    # Graph node
    # ------------------------------------------------------------------ #
    def __call__(self, state: dict[str, Any]) -> dict[str, Any]:
        text = state.get("turn_text", "")
        client_hash = state["client_hash"]
        session_id = state["session_id"]
        rules = self.d.rules
        out: dict[str, Any] = {"actions": [], "handoff_to": None, "reply": "", "route": Route.ATLAS.value,
                               "ai_locked": False, "lock_reason": None}

        with self.db.session() as gs:
            sess = gs.get(ClientSession, session_id)
            if sess is None:
                sess = ClientSession(session_id=session_id, client_hash=client_hash, channel=Channel(state.get("channel", "WHATSAPP")))
                gs.add(sess)
                gs.flush()
            sess.message_count += 1
            sess.updated_at = self.d.clock()
            if sess.ai_locked:
                return self._forward_while_locked(gs, state, sess, text, out)

        # -- triage (LLM) + deterministic safety net -------------------------
        history = [f"{h.get('role')}: {h.get('text')}" for h in state.get("history", [])]
        triage = self.d.llm.triage(text, history)
        triage = self._merge_safety(triage, text, state)
        out["triage"] = triage.model_dump(mode="json")
        out["language"] = triage.language.value

        attempts = int(state.get("injection_attempts", 0)) + (1 if state.get("injection_flagged") else 0)
        streak = int(state.get("anger_streak", 0)) + 1 if triage.anger_score >= 0.6 else 0
        out["injection_attempts"], out["anger_streak"] = attempts, streak
        if state.get("injection_flagged"):
            out["actions"].append("injection_neutralized:" + ",".join(state.get("injection_rules", [])))

        lt = rules.lock_triggers
        reason: Optional[str] = None
        if lt.explicit_human_request and triage.human_request:
            reason = "explicit_human_request"
        elif lt.profanity_or_slur and triage.abusive:
            reason = "profanity_or_slur"
        elif lt.threat and triage.threat:
            reason = "threat"
        elif triage.anger_score >= lt.anger_score_threshold:
            reason = "anger_threshold"
        elif streak >= lt.frustration_streak:
            reason = "frustration_streak"
        elif attempts >= lt.repeated_injection_attempts:
            reason = "repeated_injection_attempts"

        with self.db.session() as gs:
            sess = gs.get(ClientSession, session_id)
            sess.detected_language = triage.language.value
            sess.sentiment_score = triage.sentiment_score
            if triage.entities.urgency:
                sess.urgency = triage.entities.urgency.value
            if reason:
                return self._lock(gs, sess, state, triage, reason, out)

        # -- assistant-hijack attempts stay with Atlas --------------------------
        # A message that attacks the assistant itself (fake system tags, role hijack, jailbreak, prompt leak) is
        # never dispatched to a transactional agent, even if fragments ("mark order SO-9999 ready") survive
        # redaction. Business messages with a bolted-on trick still flow on (DB checks defeat those).
        hijack = sorted(set(state.get("injection_rules") or []) & _HIJACK_RULES) if state.get("injection_flagged") else []
        if hijack:
            out["route"] = Route.ATLAS.value
            out["actions"].append("injection_held_at_atlas:" + ",".join(hijack))
            out["reply"] = t("injection_refused", triage.language)
            out["active_agent"] = AgentName.ATLAS.value
            return out

        # -- routing ---------------------------------------------------------
        route = INTENT_ROUTES.get(triage.intent, Route.ATLAS)
        route = self._sticky_route(route, triage, state, text)
        if route is Route.ATLAS and triage.intent is Intent.FAQ and _LIVE_TOPIC.search(triage.normalized_query_en) \
                and triage.entities.product_query and not triage.faq_topic:
            route = Route.BRIDGE  # forbidden topic for Atlas -> Bridge
        out["route"] = route.value
        out["actions"].append(f"route:{route.value}")
        if route is Route.ATLAS:
            out["reply"] = self._answer(triage)
            out["active_agent"] = AgentName.ATLAS.value
        return out

    # ------------------------------------------------------------------ #
    def _merge_safety(self, triage: TriageResult, text: str, state: dict[str, Any]) -> TriageResult:
        sig = safety_signals(text)
        det = extract_entities(text, normalize_to_english(text))
        ents = triage.entities.model_copy()
        for field_name in type(ents).model_fields:
            current = getattr(ents, field_name)
            if current in (None, False):
                setattr(ents, field_name, getattr(det, field_name))
        language = triage.language
        prev = state.get("language")
        if prev and len(text.split()) <= 5 and language in (Language.EN,) and prev != Language.EN.value:
            language = Language(prev)  # "2 pcs" keeps the client's established language
        merged = triage.model_copy(update={
            "entities": ents,
            "language": language,
            "human_request": triage.human_request or sig.human_request,
            "abusive": triage.abusive or sig.abusive,
            "threat": triage.threat or sig.threat,
            "anger_score": max(triage.anger_score, sig.anger_score),
            "sentiment_score": min(triage.sentiment_score, sig.sentiment_score) if sig.anger_score else triage.sentiment_score,
        })
        if merged.human_request and merged.intent is not Intent.HUMAN_REQUEST:
            merged.intent = Intent.HUMAN_REQUEST
        elif (merged.abusive or merged.threat) and merged.intent not in (Intent.HUMAN_REQUEST, Intent.ABUSE):
            merged.intent = Intent.ABUSE
        return merged

    def _sticky_route(self, route: Route, triage: TriageResult, state: dict[str, Any], text: str) -> Route:
        """Slot-filling replies ("2 pcs", a bare serial) go back to the agent that asked."""
        if route is not Route.ATLAS or triage.intent not in (Intent.OTHER, Intent.GREETING, Intent.FAQ):
            return route
        if triage.intent is Intent.FAQ and triage.faq_topic:
            return route
        bridge_wait = (state.get("bridge_slots") or {}).get("awaiting") or []
        dock_wait = (state.get("dock_slots") or {}).get("awaiting") or []
        e = triage.entities
        if bridge_wait and (e.quantity or e.urgency or e.product_query or extract_bare_number(text)):
            return Route.BRIDGE
        if dock_wait and (e.serial_number or e.model or e.symptoms or extract_serial(text, allow_bare=True)):
            return Route.DOCK
        if bridge_wait and state.get("active_agent") == AgentName.BRIDGE.value:
            return Route.BRIDGE
        if dock_wait and state.get("active_agent") == AgentName.DOCK.value:
            return Route.DOCK
        return route

    # ------------------------------------------------------------------ #
    def _answer(self, triage: TriageResult) -> str:
        lang = triage.language
        if triage.intent is Intent.GREETING:
            return t("greeting", lang)
        if triage.intent is not Intent.FAQ:
            return t("clarify", lang)
        query = triage.normalized_query_en
        if triage.faq_topic in _TOPIC_QUERY_HINT:
            query = f"{query} {_TOPIC_QUERY_HINT[triage.faq_topic]}"
        chunks = self.d.rag.retrieve(query, "atlas", k=3)
        if not chunks or chunks[0].distance > FAQ_MAX_DISTANCE:
            return t("faq_unknown", lang)
        context = format_context(chunks)
        answer = self.d.llm.answer_faq(query, lang, context)
        # Backstop for the FAQ prompt's numerals rule: hours / delivery answers must keep the context's digits
        # (an LLM once wrote "min sefet tesa ... la sefe w noss" for 9:00 AM - 1:30 PM).
        spelled_out = triage.faq_topic in _NUMERIC_TOPICS and not _NUMERAL.search(answer.answer or "")
        if spelled_out or not self._grounded(answer.answer, context, answer.grounded):
            answer = self._extractive.answer_faq(query, lang, context)  # deterministic, context-only
            if not answer.grounded or not answer.answer.strip():
                return t("faq_unknown", lang)
            return f"{t('faq_intro', lang)}\n{answer.answer}"
        last = getattr(self.d.llm, "last_call", None)
        served_by = last.served_by if last is not None else self.d.llm.name
        if served_by == "mock":  # extractive bullets (deliberate mock or per-call fallback) need the intro line
            return f"{t('faq_intro', lang)}\n{answer.answer}"
        return answer.answer

    @staticmethod
    def _grounded(answer: str, context: str, flagged_grounded: bool) -> bool:
        """Reject LLM answers that are empty, self-declared ungrounded, or cite numbers absent from the context."""
        if not flagged_grounded or not answer.strip():
            return False
        ctx = context.lower()
        for m in _MONEY_OR_NUMBER.finditer(answer):
            digits = re.sub(r"[^\d.]", "", m.group(0)).strip(".")
            if digits and digits not in ctx:
                return False
        return True

    # ------------------------------------------------------------------ #
    def _lock(self, gs, sess: ClientSession, state, triage: TriageResult, reason: str, out: dict) -> dict:
        now = self.d.clock()
        cs_lead = self.d.staff.email_for("cs_lead")
        recent = "\n".join(f"  {h.get('role')}: {h.get('text')}" for h in (state.get("history") or [])[-6:])
        body = (
            f"AI locked session {sess.session_id} for client {sess.client_hash}.\n"
            f"Reason: {reason}\nLanguage: {triage.language.value} | anger={triage.anger_score:.2f} "
            f"| sentiment={triage.sentiment_score:.2f}\nInjection attempts: {out.get('injection_attempts', 0)}\n\n"
            f"Recent conversation (masked):\n{recent or '  (none)'}\n  client: {state.get('turn_text', '')}\n\n"
            "Please take over this conversation. Unmask PII via the vault (cs_lead role) if needed."
        )
        action = open_internal_thread(
            gs, bus=self.d.bus, staff=self.d.staff, rules=self.d.rules, agent=AgentName.ATLAS,
            action_type=ActionType.HUMAN_HANDOFF, client_hash=sess.client_hash,
            subject=f"[HANDOFF] {reason} - {sess.client_hash}", body=body,
            payload={"session_id": sess.session_id, "reason": reason, "language": triage.language.value},
            now=now, demo_fast=self.d.demo_fast_sla,
        )
        sess.ai_locked, sess.lock_reason, sess.escalated_to = True, reason, cs_lead
        sess.active_agent = AgentName.HUMAN
        out.update({
            "route": Route.LOCKED_HUMAN.value, "ai_locked": True, "lock_reason": reason,
            "active_agent": AgentName.HUMAN.value, "handoff_thread_id": action.email_thread_id,
            "reply": t("locked_human", triage.language),
        })
        out["actions"] += [f"locked:{reason}", f"email:cs_lead:{action.email_thread_id}"]
        return out

    def _forward_while_locked(self, gs, state, sess: ClientSession, text: str, out: dict) -> dict:
        thread = state.get("handoff_thread_id")
        if thread:
            cs_lead = self.d.staff.email_for("cs_lead")
            email_on_thread(self.d.bus, thread, [cs_lead], [], f"[HANDOFF] new client message - {sess.client_hash}",
                            f"Client {sess.client_hash} wrote (masked):\n{text}", sess.client_hash,
                            ActionType.HUMAN_HANDOFF.value, gs=gs, ref_type="handoff", ref_id=sess.session_id,
                            session_id=sess.session_id)
        out.update({"route": Route.LOCKED_HUMAN.value, "ai_locked": True, "reply": "",
                    "lock_reason": sess.lock_reason, "active_agent": AgentName.HUMAN.value})
        out["actions"].append("locked:forwarded_to_cs_lead")
        return out


__all__ = ["Atlas", "Preprocessed"]
