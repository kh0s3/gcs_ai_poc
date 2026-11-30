"""Phase 4: persisted internal email bus - storage, restart survival, PII guard, de-duplication, atomicity."""
from __future__ import annotations

import pytest
from sqlmodel import Session, select

from core.email_bus import AI_SENDER, InMemoryEmailBus, InternalEmail, PersistentEmailBus, content_hash
from core.models import ActionType, EmailKind, EmailMessage, PendingAction, PiiType
from tests.conftest import STAFF

RAW_PHONE = "+961 3 987 654"
RAW_EMAIL = "rami.haddad@gmail.com"


def _mail(**kw) -> InternalEmail:
    base = dict(thread_id="THR-PRICING-TEST0001", to=[STAFF["pm"]], cc=[STAFF["procurement"]],
                subject="[QUOTE] test", body="Quote request from client CLIENT_1234 (masked).")
    base.update(kw)
    return InternalEmail(**base)


@pytest.fixture
def bus(engine) -> PersistentEmailBus:
    return PersistentEmailBus(engine)


def test_send_persists_and_survives_restart(engine, bus):
    sent = bus.send(_mail(kind=EmailKind.REQUEST, session_id="wa-1", ref_type="quote_request", ref_id="DELL-R250-E2314"))
    again = PersistentEmailBus(engine)  # new process / Streamlit rerun
    [got] = again.thread("THR-PRICING-TEST0001")
    assert got.message_id == sent.message_id and got.to == [STAFF["pm"]] and got.cc == [STAFF["procurement"]]
    assert (got.kind, got.session_id, got.ref_type, got.ref_id) == (EmailKind.REQUEST, "wa-1", "quote_request",
                                                                    "DELL-R250-E2314")
    assert again.outbox_for(STAFF["procurement"]) and again.inbox_for(STAFF["pm"])
    assert list(again.threads()) == ["THR-PRICING-TEST0001"]


@pytest.mark.parametrize("bus_kind", ["persistent", "memory"])
def test_raw_client_pii_is_redacted_before_storage(engine, bus_kind):
    b = PersistentEmailBus(engine) if bus_kind == "persistent" else InMemoryEmailBus()
    sent = b.send(_mail(subject=f"call {RAW_PHONE}", body=f"Client wrote: call me on {RAW_PHONE} or {RAW_EMAIL}"))
    stored = b.get(sent.message_id)
    for text in (stored.subject, stored.body):
        assert RAW_PHONE not in text and RAW_EMAIL not in text and "987 654" not in text
    assert stored.pii_redacted and "[PHONE_REDACTED]" in stored.body and "[EMAIL_REDACTED]" in stored.body


def test_known_pii_is_replaced_by_its_vault_token(engine, bus, vault):
    token = vault.tokenize(RAW_PHONE, PiiType.PHONE)
    stored = bus.get(bus.send(_mail(body=f"reach the client at {RAW_PHONE}")).message_id)
    assert token in stored.body and RAW_PHONE not in stored.body


def test_company_contacts_are_not_redacted(bus):
    body = "Escalate via customerservice@gcscomputerpro.com or +961 76 642 942; cc stock@gcs-poc.example"
    stored = bus.get(bus.send(_mail(body=body)).message_id)
    assert stored.body == body and not stored.pii_redacted


def test_raw_pii_only_allowed_for_unmask_roles(bus):
    body = f"Client phone {RAW_PHONE}"
    to_cs = bus.get(bus.send(_mail(to=[STAFF["cs_lead"]], cc=[], body=body, allow_raw_pii=True)).message_id)
    assert RAW_PHONE in to_cs.body  # cs_lead may unmask (staff_directory.json)
    mixed = bus.get(bus.send(_mail(to=[STAFF["cs_lead"]], cc=[STAFF["stock"]], body=body, allow_raw_pii=True)).message_id)
    assert RAW_PHONE not in mixed.body  # one non-authorized recipient -> guarded
    to_pm = bus.get(bus.send(_mail(body=body, allow_raw_pii=True)).message_id)
    assert RAW_PHONE not in to_pm.body


def test_inbound_dedup_by_message_id_and_by_content(bus):
    reply = InternalEmail(thread_id="THR-PRICING-TEST0001", sender=STAFF["pm"], to=[AI_SENDER], subject="Re: q",
                          body="Approved, unit price USD 1450, valid 72h", direction="inbound")
    first = bus.receive(reply)
    assert not first.duplicate and first.email.kind is EmailKind.STAFF_REPLY and first.email.processed_at is None
    assert bus.receive(reply).duplicate  # same message_id re-delivered
    resend = reply.model_copy(update={"message_id": "<other@x>", "body": "Approved, unit price USD 1450, valid 72h\n\n"
                                      "> On Mon, AI wrote:\n> please reply"})
    assert bus.receive(resend).duplicate  # same text, only quoted history differs
    different = reply.model_copy(update={"message_id": "<third@x>", "body": "Approved, unit price USD 1400"})
    assert not bus.receive(different).duplicate
    assert len(bus.unprocessed_inbound()) == 2


def test_content_hash_ignores_case_whitespace_and_quotes():
    a = content_hash("T", "PM@x", "READY for pickup")
    assert a == content_hash("T", "pm@x", "  ready   for pickup \n> quoted line")
    assert a != content_hash("T2", "pm@x", "ready for pickup")


def test_claim_is_exactly_once(bus, engine):
    r = bus.receive(InternalEmail(thread_id="T", sender=STAFF["stock"], to=[AI_SENDER], subject="s", body="ready",
                                  direction="inbound"))
    from core.models import utcnow

    assert bus.claim(r.email.message_id, "processing", utcnow())
    assert not bus.claim(r.email.message_id, "processing", utcnow())
    bus.set_result(r.email.message_id, "order_ready:SO-1")
    assert bus.get(r.email.message_id).processing_result == "order_ready:SO-1" and not bus.unprocessed_inbound()


def test_agent_request_email_is_linked_to_pending_action(p4):
    r = p4.say("price for 1 Dell PowerEdge R250 server, urgent")
    with Session(p4.engine) as s:
        [pa] = s.exec(select(PendingAction).where(PendingAction.action_type == ActionType.QUOTE_APPROVAL)).all()
        [row] = s.exec(select(EmailMessage).where(EmailMessage.thread_id == pa.email_thread_id)).all()
    assert row.action_id == pa.action_id and row.kind is EmailKind.REQUEST and row.direction == "outbound"
    assert row.session_id == r.session_id and (row.ref_type, row.ref_id) == ("quote_request", "DELL-R250-E2314")
    assert pa.get_payload()["session_id"] == r.session_id and pa.get_payload()["language"] == "en"


def test_email_and_pending_action_commit_atomically(p4):
    """If the agent transaction fails after sending, neither the action nor its email is stored."""
    from agents.tools import AgentDB, open_internal_thread
    from core.models import AgentName

    with pytest.raises(RuntimeError):
        with AgentDB(p4.engine, "bridge").session() as gs:
            open_internal_thread(gs, bus=p4.bus, staff=p4.deps.staff, rules=p4.deps.rules, agent=AgentName.BRIDGE,
                                 action_type=ActionType.QUOTE_APPROVAL, client_hash="CLIENT_0001", subject="s",
                                 body="b", payload={"sku": "DELL-R250-E2314", "quantity": 1}, demo_fast=True)
            raise RuntimeError("crash after send")
    with Session(p4.engine) as s:
        assert not s.exec(select(PendingAction)).all() and not s.exec(select(EmailMessage)).all()


def test_no_raw_pii_in_any_persisted_email_after_conversations(p4):
    p4.say(f"Hi, my name is Rami Haddad, call me on {RAW_PHONE} or {RAW_EMAIL}. Price for 1 Dell PowerEdge R250, urgent")
    p4.say("baddi ehke ma3 7ada, esmi Rami Haddad", sender="+961 70 555 111")
    p4.say(f"still waiting, call {RAW_PHONE}", sender="+961 70 555 111")  # forwarded to the CS Lead while locked
    with Session(p4.engine) as s:
        rows = s.exec(select(EmailMessage)).all()
    assert len(rows) >= 3
    for row in rows:
        blob = f"{row.subject}\n{row.body}"
        for raw in (RAW_PHONE, "987 654", RAW_EMAIL, "Haddad", "70 555 111"):
            assert raw not in blob, (raw, row.subject)
