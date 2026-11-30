"""Seed data/gcs_poc.db: create tables, import legacy CSVs, seed live mock state.

Usage (from the project root, inside .venv):
    .venv\\Scripts\\python.exe scripts\\01_init_mock_db.py            # idempotent upsert
    .venv\\Scripts\\python.exe scripts\\01_init_mock_db.py --reset    # drop & rebuild

* CSVs in data/legacy_exports/ are READ-ONLY bulk imports (never live state).
* All client PII (fictional) is tokenized through the PII vault at import time,
  so business tables only ever hold CLIENT_xxxx tokens.
"""
from __future__ import annotations

import argparse
import csv
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy.engine import Engine  # noqa: E402
from sqlmodel import Session  # noqa: E402

from core.database import create_db_engine, drop_all, init_db  # noqa: E402
from core.models import (  # noqa: E402
    ALL_TABLES,
    DraftOrder,
    HotModel,
    OrderStatus,
    PiiType,
    ProductInventory,
    ProductWarranty,
    Quote,
    QuoteSource,
    QuoteStatus,
    Ticket,
    TicketStatus,
    utcnow,
)
from core.security import PIIVault, sign_payload  # noqa: E402

LEGACY_DIR = PROJECT_ROOT / "data" / "legacy_exports"

# Fictional clients (no real people). Staff emails use the reserved .example TLD.
CLIENTS = {
    "rami": {"name": "Rami Haddad", "phone": "+961 3 456 789"},
    "nour": {"name": "Nour Khalil", "phone": "+961 71 234 567"},
    "maya": {"name": "Maya Fares", "phone": "+961 76 345 678"},
    "karim": {"name": "Karim Mansour", "phone": "+961 1 345 678", "email": "karim.mansour@example.com"},
}
TECH_EMAILS = {
    "cctv": "tech.cctv@gcs-poc.example",
    "laptops": "tech.laptops@gcs-poc.example",
    "power": "tech.power@gcs-poc.example",
}


def _read_csv(name: str) -> list[dict[str, str]]:
    with open(LEGACY_DIR / name, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def import_inventory(session: Session) -> int:
    rows = _read_csv("inventory.csv")
    for r in rows:
        session.merge(
            ProductInventory(
                sku=r["sku"],
                brand=r["brand"],
                model=r["model"],
                category=r["category"],
                description=r["description"],
                stock_qty=int(r["stock_qty"]),
                location=r["location"],
                lead_time_days=int(r["lead_time_days"]),
                supplier_cost_usd=float(r["supplier_cost_usd"]) if r["supplier_cost_usd"] else None,
            )
        )
    return len(rows)


def import_hot_models(session: Session) -> int:
    rows = _read_csv("hot_models.csv")
    for r in rows:
        session.merge(
            HotModel(
                sku=r["sku"],
                fixed_price_usd=float(r["fixed_price_usd"]),
                max_autoquote_qty=int(r["max_autoquote_qty"]),
                valid_until=date.fromisoformat(r["valid_until"]),
            )
        )
    return len(rows)


def _add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    for day in (d.day, 30, 29, 28):
        try:
            return date(year, month, day)
        except ValueError:
            continue
    raise ValueError(d)


def import_warranty(session: Session, vault: PIIVault) -> int:
    rows = _read_csv("warranty_registry.csv")
    # Tokenize first: the vault commits in its own transaction, which must not
    # overlap with this session's open SQLite write lock.
    tokens = {r["client_phone"]: vault.client_token(r["client_phone"]) for r in rows}
    for r in rows:
        purchase = date.fromisoformat(r["purchase_date"])
        months = int(r["warranty_months"])
        session.merge(
            ProductWarranty(
                serial_number=r["serial_number"],
                sku=r["sku"],
                client_hash=tokens[r["client_phone"]],  # PII masked at import
                purchase_date=purchase,
                warranty_months=months,
                warranty_end=_add_months(purchase, months),
                coverage_terms=r["coverage_terms"],
                exclusions=r["exclusions"],
                rma_policy=r["rma_policy"],
            )
        )
    return len(rows)


def register_clients(vault: PIIVault) -> dict[str, str]:
    """Tokenize each fictional client's identity + name; return key -> CLIENT_xxxx."""
    tokens = {}
    for key, c in CLIENTS.items():
        tokens[key] = vault.client_token(c["phone"])
        vault.tokenize(c["name"], PiiType.NAME)
        if "email" in c:
            vault.tokenize(c["email"], PiiType.EMAIL)
    return tokens


def _quote(quote_id, client_hash, sku, qty, unit, source, status, valid_until, thread=None) -> Quote:
    q = Quote(
        quote_id=quote_id,
        client_hash=client_hash,
        sku=sku,
        quantity=qty,
        unit_price_usd=round(unit, 2),
        total_usd=round(unit * qty, 2),
        source=source,
        status=status,
        signature="",
        email_thread_id=thread,
        valid_until=valid_until.replace(microsecond=0),
    )
    q.signature = sign_payload(q.signing_fields())
    return q


def seed_live_state(session: Session, clients: dict[str, str]) -> dict[str, int]:
    now = utcnow().replace(microsecond=0)
    quotes = [
        # Valid autonomous hot-model quote -> happy path for Course.
        _quote("Q-2026-1001", clients["rami"], "HIK-DS2CD1043G2-I", 8, 49.00,
               QuoteSource.HOT_MODEL, QuoteStatus.ISSUED, now + timedelta(days=7)),  # 168 h policy
        # Past valid_until but status not yet swept -> Course must check the DATE.
        _quote("Q-2026-1002", clients["nour"], "ASUS-X1504VA-I5", 2, 549.00,
               QuoteSource.HOT_MODEL, QuoteStatus.ISSUED, now - timedelta(days=3)),
        # B2B server quote approved by Pricing Manager over email.
        _quote("Q-2026-1003", clients["karim"], "DELL-R250-E2314", 1, 1890.00,
               QuoteSource.PRICING_MANAGER, QuoteStatus.ISSUED, now + timedelta(days=10),
               thread="THR-PRICING-0001"),
        # Already converted into a draft order.
        _quote("Q-2026-1004", clients["maya"], "APC-BX1200MI", 3, 115.00,
               QuoteSource.HOT_MODEL, QuoteStatus.CONVERTED, now + timedelta(days=7)),
    ]
    for q in quotes:
        session.merge(q)
    session.flush()

    orders = [
        DraftOrder(
            order_id="SO-2026-0301",
            quote_id="Q-2026-1004",
            client_hash=clients["maya"],
            status=OrderStatus.SENT_TO_TEAMS,
            expected_eta=now + timedelta(days=2),
            email_thread_id="THR-ORDER-0301",
        )
    ]
    for o in orders:
        session.merge(o)

    tickets = [
        Ticket(
            ticket_id="T-2026-0501", client_hash=clients["rami"], serial_number="FJ1122334",
            sku="HIK-DS7608NXI-K2", issue_summary="NVR stopped detecting 3 of 8 cameras after a power cut",
            status=TicketStatus.OPEN, assigned_tech_email=TECH_EMAILS["cctv"],
        ),
        Ticket(
            ticket_id="T-2026-0502", client_hash=clients["nour"], serial_number="N5K0LP1234567",
            sku="ASUS-FX507ZC4-I5", issue_summary="Laptop screen flickering at 144Hz",
            status=TicketStatus.IN_REPAIR, assigned_tech_email=TECH_EMAILS["laptops"],
            last_tech_update="Display cable replaced, running 24h burn-in test", email_thread_id="THR-TECH-0502",
        ),
        Ticket(
            ticket_id="T-2026-0503", client_hash=clients["karim"], serial_number="AS2304011187",
            sku="APC-SMT1500IC", issue_summary="Replace-battery alarm on Smart-UPS",
            status=TicketStatus.RESOLVED, assigned_tech_email=TECH_EMAILS["power"],
            last_tech_update="Battery cartridge replaced under warranty", email_thread_id="THR-TECH-0503",
        ),
    ]
    for t in tickets:
        session.merge(t)
    return {"quotes": len(quotes), "draft_orders": len(orders), "tickets": len(tickets)}


def _demo_session_id(client_hash: str, channel: str = "WHATSAPP") -> str:
    return f"{channel.lower()}-{client_hash.lower()}"  # same default as GcsAssistant.handle()


def seed_demo_actions(engine: Engine, clients: dict[str, str]) -> int:
    """Live-demo starter set: 3 WAITING_INTERNAL actions + their request emails + client sessions.

    Gives the Streamlit Staff Inbox something to reply to immediately (Pricing Manager, Stock,
    CCTV technician). Idempotent: an action is only created if its thread has none yet.
    Only masked tokens are written (CLIENT_xxxx); SLA deadlines follow DEMO_FAST_SLA.
    """
    from sqlmodel import select

    from core.config import load_handoff_rules, load_staff_directory
    from core.email_bus import InternalEmail, PersistentEmailBus
    from core.models import (ActionStatus, ActionType, AgentName, Channel, ClientSession, EmailKind,
                             PendingAction)

    staff, rules = load_staff_directory(), load_handoff_rules()
    bus = PersistentEmailBus(engine)
    now = utcnow().replace(microsecond=0)
    pm, proc, sales, stock = (staff.email_for(d) for d in ("pricing_manager", "procurement", "sales", "stock"))
    demos = [
        dict(key="karim", lang="en", action_type=ActionType.QUOTE_APPROVAL, agent=AgentName.BRIDGE,
             dept="pricing_manager", to=[pm], cc=[proc], thread="THR-PRICING-DEMO0001",
             subject=f"[QUOTE] Dell PowerEdge R250 x2 - {clients['karim']}",
             body=(f"Quote request from client {clients['karim']} (masked).\n"
                   "Item: Dell PowerEdge R250 [DELL-R250-E2314, Servers]\nQuantity: 2 | Urgency: urgent\n"
                   "Stock: in stock: 1 | lead time: 21 days\nEscalation reasons: not_hot_model, quantity_above_stock\n\n"
                   "Please reply on this thread with the approved unit price, total and validity (max 336 h). "
                   "The client will not receive any number before your reply."),
             payload={"sku": "DELL-R250-E2314", "item": "Dell PowerEdge R250", "quantity": 2, "urgency": "urgent",
                      "reasons": ["not_hot_model", "quantity_above_stock"], "category": "Servers"},
             ref=("quote_request", "DELL-R250-E2314")),
        dict(key="maya", lang="arabizi", action_type=ActionType.ORDER_PREPARATION, agent=AgentName.COURSE,
             dept="stock", to=[stock], cc=[proc, sales], thread="THR-ORDER-0301",
             subject="[ORDER] SO-2026-0301 - APC Back-UPS BX1200MI x3",
             body=(f"New draft order SO-2026-0301 from verified quote Q-2026-1004 (client {clients['maya']}, masked).\n"
                   "Item: APC Back-UPS BX1200MI [APC-BX1200MI] x3\nStock at order time: available\n\n"
                   "Stock team: please prepare and REPLY ON THIS THREAD when the order is ready for pickup/delivery.\n"
                   "The client will not be told it is ready before your confirmation."),
             payload={"order_id": "SO-2026-0301", "quote_id": "Q-2026-1004", "sku": "APC-BX1200MI", "quantity": 3,
                      "expected_eta": (now + timedelta(days=2)).isoformat(), "in_stock": True,
                      "product": "APC Back-UPS BX1200MI"},
             ref=("order", "SO-2026-0301")),
        dict(key="rami", lang="fr", action_type=ActionType.TECH_UPDATE, agent=AgentName.DOCK,
             dept="technician", to=[TECH_EMAILS["cctv"]], cc=[], thread="THR-TECH-0501",
             subject="[TICKET] T-2026-0501 - Hikvision NVR S/N FJ1122334",
             body=(f"Support ticket T-2026-0501 for client {clients['rami']} (masked).\n"
                   "Device: Hikvision DS-7608NXI-K2 [HIK-DS7608NXI-K2] | Category: Security\nSerial: FJ1122334\n"
                   "Reported symptoms: NVR stopped detecting 3 of 8 cameras after a power cut\n\n"
                   "Please reply on this thread with your diagnosis / next step. The client will not be told any "
                   "repair status, replacement or RMA decision before your reply."),
             payload={"ticket_id": "T-2026-0501", "serial": "FJ1122334", "sku": "HIK-DS7608NXI-K2",
                      "category": "Security", "registry": "registry_found"},
             ref=("ticket", "T-2026-0501")),
    ]
    created = 0
    with Session(engine) as session:
        for d in demos:
            if d["action_type"] is ActionType.TECH_UPDATE:  # every run: seed_live_state re-merges the ticket
                ticket = session.get(Ticket, "T-2026-0501")
                ticket.status, ticket.email_thread_id = TicketStatus.WAITING_TECH, d["thread"]
                session.add(ticket)
            if session.exec(select(PendingAction).where(PendingAction.email_thread_id == d["thread"])).first():
                continue
            client = clients[d["key"]]
            sid = _demo_session_id(client)
            if session.get(ClientSession, sid) is None:
                session.add(ClientSession(session_id=sid, client_hash=client, channel=Channel.WHATSAPP,
                                          active_agent=d["agent"], detected_language=d["lang"]))
            action = PendingAction(
                client_hash=client, active_agent=d["agent"], action_type=d["action_type"], waiting_on_dept=d["dept"],
                assigned_staff_email=d["to"][0], email_thread_id=d["thread"], created_at=now,
                sla_deadline_at=now + rules.sla_window(d["action_type"]), status=ActionStatus.WAITING_INTERNAL)
            action.set_payload({**d["payload"], "session_id": sid, "language": d["lang"], "cc": d["cc"]})
            session.add(action)
            session.flush()
            bus.send(InternalEmail(
                message_id=f"<demo-{d['thread'].lower()}@gcs-poc.example>", thread_id=d["thread"], to=d["to"],
                cc=d["cc"], subject=d["subject"], body=d["body"], kind=EmailKind.REQUEST,
                action_type=d["action_type"].value, action_id=action.action_id, client_hash=client, session_id=sid,
                ref_type=d["ref"][0], ref_id=d["ref"][1], created_at=now), session=session)
            created += 1
        session.commit()
    return created


def table_counts(engine: Engine) -> dict[str, int]:
    from sqlalchemy import text

    with engine.connect() as conn:
        return {t: conn.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar_one() for t in ALL_TABLES}


def main(argv: list[str] | None = None) -> dict[str, int]:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reset", action="store_true", help="drop and recreate all tables first")
    parser.add_argument("--db-url", default=None, help="override DATABASE_URL")
    parser.add_argument("--no-demo-actions", action="store_true",
                        help="skip the 3 live-demo pending actions + emails (agent unit tests start from an empty queue)")
    args = parser.parse_args(argv)

    engine = create_db_engine(args.db_url)
    if args.reset:
        drop_all(engine)
    init_db(engine)

    vault = PIIVault(engine)
    clients = register_clients(vault)
    with Session(engine) as session:
        import_inventory(session)
        session.commit()
    with Session(engine) as session:
        import_warranty(session, vault)  # tokenizes before writing
        import_hot_models(session)
        seed_live_state(session, clients)
        session.commit()
    if not args.no_demo_actions:
        seed_demo_actions(engine, clients)

    counts = table_counts(engine)
    engine.dispose()
    print(f"Seeded {engine.url.database}")
    for table, n in counts.items():
        print(f"  {table:<20} {n:>4}")
    return counts


if __name__ == "__main__":
    main()
