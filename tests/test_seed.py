from datetime import date

from sqlmodel import Session, select

from core.database import create_db_engine
from core.models import HotModel, PiiVault, ProductInventory, ProductWarranty, Quote, Ticket, utcnow
from core.security import verify_signature


def _seed(seed_module, db_url):
    counts = seed_module.main(["--db-url", db_url, "--reset"])
    return counts, create_db_engine(db_url)


def test_seed_populates_tables(seed_module, db_url):
    counts, _ = _seed(seed_module, db_url)
    assert counts["products_inventory"] >= 30
    assert counts["hot_models"] >= 10
    assert counts["products_warranty"] >= 5
    assert counts["quotes"] == 4 and counts["tickets"] == 3 and counts["draft_orders"] == 1
    assert counts["pending_actions"] == 3 and counts["sessions"] == 3 and counts["email_messages"] == 3  # live demo set
    assert counts["client_notifications"] == 0


def test_seed_is_idempotent(seed_module, db_url):
    first, _ = _seed(seed_module, db_url)
    second = seed_module.main(["--db-url", db_url])  # no reset -> upsert
    assert first == second


def test_catalog_covers_gcs_categories(seed_module, db_url):
    _, eng = _seed(seed_module, db_url)
    with Session(eng) as s:
        cats = {p.category for p in s.exec(select(ProductInventory))}
        brands = {p.brand for p in s.exec(select(ProductInventory))}
    assert {"Laptops", "Servers", "Printers", "Security", "UPS & Solar", "Networking", "Cables"} <= cats
    assert {"Hikvision", "APC", "Asus"} <= brands


def test_hot_models_reference_inventory(seed_module, db_url):
    _, eng = _seed(seed_module, db_url)
    with Session(eng) as s:
        for hot in s.exec(select(HotModel)):
            assert s.get(ProductInventory, hot.sku) is not None


def test_no_raw_pii_outside_vault(seed_module, db_url):
    _, eng = _seed(seed_module, db_url)
    with Session(eng) as s:
        hashes = {w.client_hash for w in s.exec(select(ProductWarranty))}
        hashes |= {q.client_hash for q in s.exec(select(Quote))}
        hashes |= {t.client_hash for t in s.exec(select(Ticket))}
        assert all(h.startswith("CLIENT_") for h in hashes)
        vault_tokens = {v.token for v in s.exec(select(PiiVault))}
        assert hashes <= vault_tokens


def test_seeded_quotes_signed_and_one_expired(seed_module, db_url):
    _, eng = _seed(seed_module, db_url)
    with Session(eng) as s:
        quotes = {q.quote_id: q for q in s.exec(select(Quote))}
    for q in quotes.values():
        assert verify_signature(q.signing_fields(), q.signature), q.quote_id
    assert quotes["Q-2026-1002"].valid_until < utcnow()  # expired by date
    assert quotes["Q-2026-1001"].valid_until > utcnow()


def test_warranty_mix_of_valid_and_expired(seed_module, db_url):
    _, eng = _seed(seed_module, db_url)
    today = date(2026, 11, 30)
    with Session(eng) as s:
        rows = list(s.exec(select(ProductWarranty)))
    assert any(r.warranty_end >= today for r in rows)
    assert any(r.warranty_end < today for r in rows)


def test_no_demo_actions_flag_gives_empty_queue(seed_module, db_url):
    counts = seed_module.main(["--db-url", db_url, "--reset", "--no-demo-actions"])
    assert counts["pending_actions"] == counts["email_messages"] == counts["sessions"] == 0


def test_demo_actions_are_linked_masked_and_wakeable(seed_module, db_url, kb):
    """Fresh demo: the Staff Inbox has 3 live threads and each one wakes its agent on a staff reply."""
    from agents.deps import AgentDeps
    from agents.llm import get_llm
    from agents.wakeups import StaffReplyProcessor
    from core.config import load_handoff_rules, load_staff_directory
    from core.email_bus import PersistentEmailBus
    from core.models import ActionStatus, ClientNotification, EmailMessage, PendingAction, TicketStatus
    from core.security import PIIMasker, PIIVault, SlidingWindowRateLimiter

    counts, eng = _seed(seed_module, db_url)
    with Session(eng) as s:
        actions = s.exec(select(PendingAction)).all()
        mails = s.exec(select(EmailMessage)).all()
        assert {a.action_type.value for a in actions} == {"QUOTE_APPROVAL", "ORDER_PREPARATION", "TECH_UPDATE"}
        assert all(a.status is ActionStatus.WAITING_INTERNAL for a in actions)
        by_action = {m.action_id: m for m in mails}
        for a in actions:
            m = by_action[a.action_id]
            assert m.thread_id == a.email_thread_id and m.session_id == a.get_payload()["session_id"]
            assert "+961" not in m.body and "Haddad" not in m.body and "CLIENT_" in m.body
        assert s.get(Ticket, "T-2026-0501").status is TicketStatus.WAITING_TECH
    vault = PIIVault(eng)
    deps = AgentDeps(engine=eng, llm=get_llm("mock"), rag=kb, bus=PersistentEmailBus(eng),
                     staff=load_staff_directory(), rules=load_handoff_rules(), vault=vault, masker=PIIMasker(vault),
                     limiter=SlidingWindowRateLimiter(100, 60), demo_fast_sla=True)
    p = StaffReplyProcessor(deps)
    assert p.submit_reply("THR-PRICING-DEMO0001", "pricing.manager@gcs-poc.example",
                          "APPROVED unit price USD 1,850, valid 72h").result.startswith("quote_issued:")
    assert p.submit_reply("THR-ORDER-0301", "stock@gcs-poc.example", "READY for pickup").result == \
        "order_ready:SO-2026-0301"
    assert p.submit_reply("THR-TECH-0501", "tech.cctv@gcs-poc.example",
                          "STATUS: IN_REPAIR\nCLIENT: PoE switch port replaced.").result == \
        "ticket_update:T-2026-0501:IN_REPAIR"
    with Session(eng) as s:
        notes = s.exec(select(ClientNotification)).all()
    assert len(notes) == 3 and {n.language for n in notes} == {"en", "arabizi", "fr"}
    again = seed_module.main(["--db-url", db_url])  # re-run without reset never duplicates demo actions
    assert again["pending_actions"] == 3
