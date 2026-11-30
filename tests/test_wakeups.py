"""Phase 4: staff email replies wake Bridge / Course / Dock / Atlas - end to end, idempotent, guarded."""
from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from sqlmodel import Session, select

from agents.schemas import Route
from core.email_bus import AI_SENDER, InternalEmail
from core.models import (
    ActionStatus,
    ActionType,
    ClientNotification,
    ClientSession,
    DraftOrder,
    EmailKind,
    EmailMessage,
    OrderStatus,
    PendingAction,
    Quote,
    QuoteSource,
    QuoteStatus,
    Ticket,
    TicketStatus,
)
from core.security import verify_signature
from core.state_tracker import client_notifications
from tests.conftest import SEED_CLIENTS, STAFF


def actions(p4, action_type: ActionType) -> list[PendingAction]:
    with Session(p4.engine) as s:
        return s.exec(select(PendingAction).where(PendingAction.action_type == action_type)
                      .order_by(PendingAction.action_id)).all()


def one_action(p4, action_type: ActionType) -> PendingAction:
    rows = actions(p4, action_type)
    assert len(rows) == 1, rows
    return rows[0]


def get(p4, model, pk):
    with Session(p4.engine) as s:
        return s.get(model, pk)


def quotes_of(p4, client_hash: str) -> list[Quote]:
    with Session(p4.engine) as s:
        return s.exec(select(Quote).where(Quote.client_hash == client_hash)).all()


def system_replies(p4, thread_id: str) -> list[InternalEmail]:
    return [e for e in p4.bus.thread(thread_id) if e.kind is EmailKind.SYSTEM_REPLY]


# ============================================================================
# BRIDGE <- Pricing Manager / Procurement
# ============================================================================
def test_pm_approval_issues_signed_quote_and_notifies_client_in_their_language(p4):
    first = p4.say("2adde l Dell PowerEdge R250? 3ajil")
    assert first.route is Route.BRIDGE and "ask:quantity" in first.actions
    r = p4.say("1 bas")  # slot-filling turn -> Track B (not a hot model)
    assert r.route is Route.BRIDGE and r.language.value == "arabizi"
    pa = one_action(p4, ActionType.QUOTE_APPROVAL)
    res = p4.reply(pa.email_thread_id, STAFF["pm"],
                   "APPROVED unit price USD 1,890, valid 72h.\n\nBest regards,\nNadine\n\n> (max 336 h)")
    assert res.status == "processed" and res.result.startswith("quote_issued:") and res.agent == "bridge"
    qid = res.result.split(":")[1]
    q = get(p4, Quote, qid)
    assert q.source is QuoteSource.PRICING_MANAGER and q.status is QuoteStatus.ISSUED and q.client_hash == r.client_hash
    assert (q.sku, q.quantity, q.unit_price_usd, q.total_usd) == ("DELL-R250-E2314", 1, 1890.0, 1890.0)
    assert verify_signature(q.signing_fields(), q.signature) and q.email_thread_id == pa.email_thread_id
    assert q.valid_until - q.created_at == timedelta(hours=72)
    after = get(p4, PendingAction, pa.action_id)
    assert after.status is ActionStatus.RESOLVED and after.resolved_at and after.get_payload()["quote_id"] == qid
    [n] = client_notifications(p4.engine, session_id=r.session_id)
    assert n.kind == "quote_issued" and n.language == "arabizi" and qid in n.text and "1,890.00" in n.text
    assert n.text.startswith("Khabar 7elo") and n.agent.value == "bridge"
    # LangGraph thread now knows the quote: "confirm" converts it through Course's anti-fraud check
    state = p4.assistant.state(r.session_id)
    assert state["last_quote_id"] == qid and not state["bridge_slots"]["pending"]
    assert state["history"][-1]["agent"] == "bridge" and qid in state["history"][-1]["text"]
    conf = p4.say(f"mwefe2 {qid}")
    assert conf.route is Route.COURSE and any(a.startswith("order_created:") for a in conf.actions)
    [ack] = system_replies(p4, pa.email_thread_id)
    assert qid in ack.body and ack.to == [STAFF["pm"]] and ack.in_reply_to == res.message_id


def test_validity_is_capped_at_policy_maximum(p4):
    p4.say("price for 1 Dell PowerEdge R250 server, urgent")
    pa = one_action(p4, ActionType.QUOTE_APPROVAL)
    res = p4.reply(pa.email_thread_id, STAFF["pm"], "unit price 1800 USD, valid 30 days")
    q = get(p4, Quote, res.result.split(":")[1])
    assert q.valid_until - q.created_at == timedelta(hours=336)  # handoff_rules: pm_quote_max_validity_hours


def test_pm_replying_twice_never_issues_a_second_quote(p4):
    r = p4.say("price for 1 Dell PowerEdge R250 server, urgent")
    pa = one_action(p4, ActionType.QUOTE_APPROVAL)
    first = p4.reply(pa.email_thread_id, STAFF["pm"], "Approved, unit price USD 1800, valid 72h")
    again = p4.reply(pa.email_thread_id, STAFF["pm"], "Sorry, correction: unit price USD 1700")
    assert first.status == "processed" and again.status == "ignored" and again.result == "ignored:action_resolved"
    assert len(quotes_of(p4, r.client_hash)) == 1 and quotes_of(p4, r.client_hash)[0].unit_price_usd == 1800
    assert len(client_notifications(p4.engine, session_id=r.session_id)) == 1
    assert "already RESOLVED" in system_replies(p4, pa.email_thread_id)[-1].body


def test_redelivered_email_is_a_duplicate(p4):
    r = p4.say("price for 1 Dell PowerEdge R250 server, urgent")
    pa = one_action(p4, ActionType.QUOTE_APPROVAL)
    first = p4.reply(pa.email_thread_id, STAFF["pm"], "unit price USD 1800", message_id="<pm-1@gcs>")
    dup_id = p4.reply(pa.email_thread_id, STAFF["pm"], "unit price USD 1800", message_id="<pm-1@gcs>")
    dup_text = p4.reply(pa.email_thread_id, STAFF["pm"], "Unit price USD 1800 ")
    assert first.status == "processed" and dup_id.status == dup_text.status == "duplicate"
    assert dup_id.result.startswith("quote_issued:")  # reports what the original did
    assert len(quotes_of(p4, r.client_hash)) == 1


def test_concurrent_processing_of_one_reply_is_exactly_once(p4):
    r = p4.say("price for 1 Dell PowerEdge R250 server, urgent")
    pa = one_action(p4, ActionType.QUOTE_APPROVAL)
    received = p4.bus.receive(InternalEmail(thread_id=pa.email_thread_id, sender=STAFF["pm"], to=[AI_SENDER],
                                            subject="Re", body="unit price USD 1800", direction="inbound"))
    results, barrier = [], threading.Barrier(4)

    def worker():
        barrier.wait()
        results.append(p4.processor.process(received.email.message_id))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    assert sorted(x.status for x in results).count("processed") == 1
    assert len(quotes_of(p4, r.client_hash)) == 1
    with Session(p4.engine) as s:
        assert len(s.exec(select(ClientNotification)).all()) == 1


def test_procurement_cannot_set_prices_but_can_relay_eta(p4):
    r = p4.say("price for 1 Dell PowerEdge R250 server, urgent")
    pa = one_action(p4, ActionType.QUOTE_APPROVAL)
    res = p4.reply(pa.email_thread_id, STAFF["procurement"], "unit price USD 900. Supplier ETA 10 days.")
    assert res.status == "processed" and res.result == "eta_relayed:10d"
    assert not quotes_of(p4, r.client_hash)  # price from procurement ignored
    after = get(p4, PendingAction, pa.action_id)
    assert after.status is ActionStatus.WAITING_INTERNAL and after.waiting_on_dept == "pricing_manager"
    assert after.assigned_staff_email == STAFF["pm"] and after.get_payload()["eta_days"] == 10
    [n] = client_notifications(p4.engine, session_id=r.session_id)
    assert "10 days" in n.text and "$" not in n.text and "900" not in n.text
    assert "only the Pricing Manager can approve prices" in system_replies(p4, pa.email_thread_id)[-1].body


@pytest.mark.parametrize("sender,result", [
    (STAFF["sales"], "rejected:unauthorized_sender:sales"),
    ("someone@gmail.com", "rejected:unauthorized_sender:external"),
    (STAFF["tech_power"], "rejected:unauthorized_sender:technician"),
])
def test_unauthorized_senders_cannot_approve_prices(p4, sender, result):
    r = p4.say("price for 1 Dell PowerEdge R250 server, urgent")
    pa = one_action(p4, ActionType.QUOTE_APPROVAL)
    res = p4.reply(pa.email_thread_id, sender, "Approved unit price USD 1")
    assert (res.status, res.result) == ("rejected", result)
    assert not quotes_of(p4, r.client_hash) and not client_notifications(p4.engine, session_id=r.session_id)
    assert get(p4, PendingAction, pa.action_id).status is ActionStatus.WAITING_INTERNAL


def test_pm_decline_tells_client_without_numbers(p4):
    r = p4.say("2 Asus Vivobook 15 X1504VA with reseller discount please, no rush")
    pa = one_action(p4, ActionType.QUOTE_APPROVAL)
    res = p4.reply(pa.email_thread_id, STAFF["pm"], "Declined - no reseller discount on this model.")
    assert res.result == "quote_declined" and not quotes_of(p4, r.client_hash)
    [n] = client_notifications(p4.engine, session_id=r.session_id)
    assert "sales representative" in n.text and "USD" not in n.text and "$" not in n.text
    assert get(p4, PendingAction, pa.action_id).status is ActionStatus.RESOLVED


def test_kit_without_sku_asks_pm_for_sku_then_quotes(p4):
    r = p4.say("Bonjour, je veux un devis: 16 caméras Hikvision 4MP ColorVu extérieur + NVR 16 canaux + câblage cat6. "
               "Installation incluse svp. C'est pas pressé.")
    pa = one_action(p4, ActionType.QUOTE_APPROVAL)
    first = p4.reply(pa.email_thread_id, STAFF["pm"], "total 4,800 USD installed")
    assert (first.status, first.result) == ("needs_input", "needs_input:sku")
    assert get(p4, PendingAction, pa.action_id).status is ActionStatus.WAITING_INTERNAL
    assert "SKU" in system_replies(p4, pa.email_thread_id)[-1].body


def test_missing_price_asks_pm_again(p4):
    p4.say("price for 1 Dell PowerEdge R250 server, urgent")
    pa = one_action(p4, ActionType.QUOTE_APPROVAL)
    res = p4.reply(pa.email_thread_id, STAFF["pm"], "looks fine to me")
    assert res.result == "needs_input:price" and "APPROVED unit price" in system_replies(p4, pa.email_thread_id)[-1].body


# ============================================================================
# COURSE <- Stock / Sales
# ============================================================================
@pytest.fixture
def order_flow(p4):
    rami = SEED_CLIENTS["rami"]
    r = p4.say("mwefe2 3al devis Q-2026-1001", sender=rami)
    order_id = next(a.split(":")[1] for a in r.actions if a.startswith("order_created:"))
    return rami, r, order_id, one_action(p4, ActionType.ORDER_PREPARATION)


def test_order_ready_only_after_stock_confirmation(p4, order_flow):
    rami, r, order_id, pa = order_flow
    early = p4.reply(pa.email_thread_id, STAFF["sales"], "Dispatched to the client")
    assert early.result == "rejected:needs_stock_confirmation"
    assert not get(p4, DraftOrder, order_id).stock_confirmed
    assert "order_ready" not in " ".join(p4.say("ayne sar l order? jehez?", sender=rami).actions)
    sales_ready = p4.reply(pa.email_thread_id, STAFF["sales"], "it's ready")
    assert sales_ready.result == "rejected:only_stock_confirms_ready"

    delay = p4.reply(pa.email_thread_id, STAFF["stock"], "Not ready yet, new ETA 2 days")
    assert delay.result == f"order_delayed:{order_id}:2d"
    assert get(p4, PendingAction, pa.action_id).status is ActionStatus.WAITING_INTERNAL

    ready = p4.reply(pa.email_thread_id, STAFF["stock"], "READY for pickup at Sarba")
    assert ready.result == f"order_ready:{order_id}"
    o = get(p4, DraftOrder, order_id)
    assert o.stock_confirmed and o.stock_confirmed_at and o.status is OrderStatus.READY_CONFIRMED
    assert get(p4, PendingAction, pa.action_id).status is ActionStatus.RESOLVED
    status = p4.say("ayne sar l order?", sender=rami)
    assert f"order_ready:{order_id}" in status.actions
    assert p4.reply(pa.email_thread_id, STAFF["stock"], "yes it is ready, packed").result == "ignored:already_ready"

    assert p4.reply(pa.email_thread_id, STAFF["sales"], "Handed to Aramex, out for delivery").result == \
        f"order_dispatched:{order_id}"
    assert p4.reply(pa.email_thread_id, STAFF["sales"], "dispatched again?").result == "ignored:already_dispatched"
    assert p4.reply(pa.email_thread_id, STAFF["sales"], "Delivered and signed").result == f"order_delivered:{order_id}"
    assert get(p4, DraftOrder, order_id).status is OrderStatus.DELIVERED
    kinds = [n.kind for n in client_notifications(p4.engine, session_id=r.session_id)]
    assert kinds == ["order_delayed", "order_ready", "order_dispatched", "order_delivered"]


def test_stock_reply_to_cancelled_order_is_ignored(p4, order_flow):
    rami, r, order_id, pa = order_flow
    c = p4.say(f"cancel order {order_id}", sender=rami)
    assert f"order_cancelled:{order_id}" in c.actions
    res = p4.reply(pa.email_thread_id, STAFF["stock"], "READY for pickup")
    assert (res.status, res.result) == ("ignored", "ignored:order_cancelled")
    o = get(p4, DraftOrder, order_id)
    assert not o.stock_confirmed and o.status is OrderStatus.CANCELLED
    assert not client_notifications(p4.engine, session_id=r.session_id)


# ============================================================================
# DOCK <- technician
# ============================================================================
@pytest.fixture
def ticket_flow(p4):
    p4.say("ya zalame l UPS kharben, bi zammer kil shway w fi daw a7mar")
    r = p4.say("APC Smart-UPS 1500, S/N AS2210098871, continuous beep")
    tid = next(a.split(":")[1] for a in r.actions if a.startswith("ticket_opened:"))
    return r, tid, one_action(p4, ActionType.TECH_UPDATE)


def test_technician_update_strips_internal_notes_and_keeps_tracking(p4, ticket_flow):
    r, tid, pa = ticket_flow
    res = p4.reply(pa.email_thread_id, STAFF["tech_power"],
                   "STATUS: IN_REPAIR\nDiagnosis: battery pack failed\n"
                   "CLIENT: We are replacing the battery; expect it ready in 3 days.\n"
                   "INTERNAL: supplier cost of RBC7 is 60 USD, check margin")
    assert res.result == f"ticket_update:{tid}:IN_REPAIR:internal_notes_stripped"
    tk = get(p4, Ticket, tid)
    assert tk.status is TicketStatus.IN_REPAIR and not tk.rma_authorized
    assert tk.last_tech_update == "We are replacing the battery; expect it ready in 3 days."
    after = get(p4, PendingAction, pa.action_id)
    assert after.status is ActionStatus.WAITING_INTERNAL and after.reminder_count == 0  # repair continues
    [n] = client_notifications(p4.engine, session_id=r.session_id)
    assert n.language == "en" and "replacing the battery" in n.text
    for leak in ("supplier", "margin", "60 USD", "RBC7"):
        assert leak not in n.text
    status = p4.say(f"ticket {tid} status?")
    assert "replacing the battery" in status.text


def test_only_assigned_technician_can_update(p4, ticket_flow):
    r, tid, pa = ticket_flow
    res = p4.reply(pa.email_thread_id, STAFF["tech_cctv"], "RMA approved")
    assert res.result == "rejected:not_assigned_technician"
    tk = get(p4, Ticket, tid)
    assert tk.status is TicketStatus.WAITING_TECH and not tk.rma_authorized and tk.last_tech_update is None


def test_rma_only_from_technician_then_ticket_closes(p4, ticket_flow):
    r, tid, pa = ticket_flow
    res = p4.reply(pa.email_thread_id, STAFF["tech_power"], "RMA approved - unit will be swapped, ETA 5 days.")
    assert res.result == f"ticket_update:{tid}:RMA_APPROVED"
    tk = get(p4, Ticket, tid)
    assert tk.rma_authorized and tk.status is TicketStatus.RMA_APPROVED
    assert get(p4, PendingAction, pa.action_id).status is ActionStatus.RESOLVED
    done = p4.reply(pa.email_thread_id, STAFF["tech_power"], "Replacement unit in, ready for pickup")
    assert done.result == f"ticket_update:{tid}:RESOLVED"  # progress after RESOLVED action is still allowed
    late = p4.reply(pa.email_thread_id, STAFF["tech_power"], "one more note: unit tested 24h")
    assert (late.status, late.result) == ("ignored", "ignored:ticket_closed")
    assert len(client_notifications(p4.engine, session_id=r.session_id)) == 2


# ============================================================================
# ATLAS <- CS Lead (human handoff)
# ============================================================================
def test_cs_lead_unlock_and_relay(p4):
    r = p4.say("baddi ehke ma3 7ada")
    assert r.ai_locked
    pa = one_action(p4, ActionType.HUMAN_HANDOFF)
    wrong = p4.reply(pa.email_thread_id, STAFF["stock"], "UNLOCK")
    assert wrong.status == "rejected"
    res = p4.reply(pa.email_thread_id, STAFF["cs_lead"],
                   "Called the client, all sorted.\nCLIENT: Ahla, ana Maya men GCS. 7allayna l mawdou3. UNLOCK")
    assert res.result == "handoff_acknowledged+session_unlocked+relayed_to_client"
    assert not get(p4, ClientSession, r.session_id).ai_locked
    [n] = client_notifications(p4.engine, session_id=r.session_id)
    assert n.agent.value == "human" and "7allayna" in n.text
    after = p4.say("ayya se3a btefta7o l sabet?")
    assert after.route is Route.ATLAS and not after.ai_locked and "1:30" in after.text


# ============================================================================
# Plumbing
# ============================================================================
def test_reply_on_unknown_thread_is_recorded_without_action(p4):
    res = p4.reply("THR-PRICING-DEADBEEF", STAFF["pm"], "unit price 10 USD")
    assert (res.status, res.result) == ("no_action", "ignored:no_pending_action")
    assert p4.bus.get(res.message_id).processed_at is not None


def test_handler_crash_is_recorded_and_not_retried_forever(p4, monkeypatch):
    p4.say("price for 1 Dell PowerEdge R250 server, urgent")
    pa = one_action(p4, ActionType.QUOTE_APPROVAL)

    def boom(*a, **k):
        raise ValueError("parser exploded")

    monkeypatch.setattr(p4.processor, "_bridge", boom)
    res = p4.reply(pa.email_thread_id, STAFF["pm"], "unit price 1800 USD")
    assert res.status == "error" and "ValueError" in res.result
    assert not p4.bus.unprocessed_inbound()  # poison message closed
    assert get(p4, PendingAction, pa.action_id).status is ActionStatus.WAITING_INTERNAL  # nothing half-applied


def test_inbound_persisted_with_links(p4):
    p4.say("price for 1 Dell PowerEdge R250 server, urgent")
    pa = one_action(p4, ActionType.QUOTE_APPROVAL)
    res = p4.reply(pa.email_thread_id, STAFF["pm"], "unit price 1800 USD, valid 48h")
    with Session(p4.engine) as s:
        row = s.get(EmailMessage, res.message_id)
    assert row.direction == "inbound" and row.kind is EmailKind.STAFF_REPLY and row.sender == STAFF["pm"]
    assert row.processing_result == res.result and row.processed_at is not None
