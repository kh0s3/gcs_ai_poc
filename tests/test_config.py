"""Phase 2: staff directory + handoff rules are valid, consistent with seed data and the RAG docs."""
from __future__ import annotations

import csv
import json
from datetime import timedelta

import pytest
from pydantic import ValidationError

from core.config import (
    HANDOFF_RULES_PATH,
    STAFF_DIRECTORY_PATH,
    StaffDirectory,
    load_handoff_rules,
    load_staff_directory,
)
from core.models import ActionType
from core.settings import DATA_DIR


@pytest.fixture(scope="module")
def staff():
    return load_staff_directory()


@pytest.fixture(scope="module")
def rules():
    return load_handoff_rules()


# ---- staff directory --------------------------------------------------------
def test_required_departments_present(staff):
    for dept in ("pricing_manager", "procurement", "sales", "stock", "cs_lead"):
        assert staff.email_for(dept).endswith("@gcs-poc.example")


def test_technician_emails_match_seeded_tickets(staff, seed_module):
    assert {t.email for t in staff.technicians.values()} == set(seed_module.TECH_EMAILS.values())


def test_every_inventory_category_routes_to_a_technician(staff):
    with open(DATA_DIR / "legacy_exports" / "inventory.csv", encoding="utf-8") as fh:
        categories = {r["category"] for r in csv.DictReader(fh)}
    assert categories <= set(staff.category_to_technician)
    assert staff.technician_for_category("Security").email == "tech.cctv@gcs-poc.example"
    assert staff.technician_for_category("UPS & Solar").email == "tech.power@gcs-poc.example"
    assert staff.technician_for_category("Unknown thing").email == staff.technicians[staff.default_technician].email


def test_thread_routing_matches_agent_workflows(staff):
    to, cc = staff.route(ActionType.QUOTE_APPROVAL)
    assert to == [staff.email_for("pricing_manager")] and cc == [staff.email_for("procurement")]
    to, cc = staff.route(ActionType.ORDER_PREPARATION)
    assert set(to + cc) == {staff.email_for(d) for d in ("procurement", "sales", "stock")}
    to, _ = staff.route(ActionType.TECH_UPDATE, category="Laptops")
    assert to == ["tech.laptops@gcs-poc.example"]
    assert staff.route(ActionType.HUMAN_HANDOFF)[0] == [staff.email_for("cs_lead")]


def test_only_cs_lead_and_management_can_unmask(staff):
    assert {d for d in staff.departments if staff.can_unmask(d)} == {"cs_lead", "management"}


def test_staff_directory_rejects_bad_references():
    raw = json.loads(STAFF_DIRECTORY_PATH.read_text(encoding="utf-8"))
    raw["category_to_technician"]["Laptops"] = "ghost"
    with pytest.raises(ValidationError):
        StaffDirectory.model_validate(raw)
    raw = json.loads(STAFF_DIRECTORY_PATH.read_text(encoding="utf-8"))
    raw["departments"]["stock"]["email"] = "stock@gmail.com"
    with pytest.raises(ValidationError):
        StaffDirectory.model_validate(raw)


# ---- handoff rules ----------------------------------------------------------
def test_every_action_type_has_sla_and_known_dept(rules, staff):
    for action in ActionType:
        dept = rules.sla[action].waiting_on_dept
        assert dept == "technician" or dept in staff.departments


def test_demo_fast_sla_is_20_to_30_seconds(rules):
    for action in ActionType:
        assert timedelta(seconds=20) <= rules.sla_window(action, demo_fast=True) <= timedelta(seconds=30)
        assert rules.sla_window(action, demo_fast=False) >= timedelta(minutes=15)


def test_demo_fast_sla_reads_env(rules, monkeypatch):
    monkeypatch.setenv("DEMO_FAST_SLA", "true")
    assert rules.sla_window(ActionType.QUOTE_APPROVAL) == timedelta(seconds=25)
    monkeypatch.setenv("DEMO_FAST_SLA", "false")
    assert rules.sla_window(ActionType.QUOTE_APPROVAL) == timedelta(minutes=120)


def test_escalation_after_two_reminders(rules):
    assert rules.reminders.max_reminders == 2 and rules.reminders.escalate_to == "cs_lead"
    assert not rules.should_escalate(1) and rules.should_escalate(2)


def test_lock_triggers(rules):
    lt = rules.lock_triggers
    assert lt.explicit_human_request and lt.profanity_or_slur and lt.threat
    assert 0.5 < lt.anger_score_threshold <= 1
    assert set(lt.unlock_roles) == {"cs_lead", "management"}


def test_atlas_never_owns_live_topics(rules):
    assert {"product_price", "live_stock", "warranty_status", "ticket_status", "order_status"} <= set(
        rules.atlas["forbidden_topics"])
    assert not set(rules.atlas["allowed_faq_topics"]) & set(rules.atlas["forbidden_topics"])


def test_quote_rules_match_quoting_guidelines_doc(rules):
    doc = (DATA_DIR / "rag_docs" / "quoting_guidelines.md").read_text(encoding="utf-8")
    assert f"{rules.bridge.hot_quote_validity_hours} hours" in doc
    assert f"{rules.bridge.pm_quote_max_validity_hours} hours" in doc
    assert "excluding 11% VAT" in doc and rules.bridge.quote_vat_default == "excluded"
    assert "default_max_autoquote_qty" in doc


def test_seeded_quotes_respect_validity_policy(db_url, seed_module, rules):
    from sqlmodel import Session, select

    from core.database import create_db_engine
    from core.models import Quote, QuoteSource, QuoteStatus

    seed_module.main(["--db-url", db_url, "--reset"])
    engine = create_db_engine(db_url)
    try:
        with Session(engine) as s:
            quotes = s.exec(select(Quote).where(Quote.status == QuoteStatus.ISSUED)).all()
            assert quotes
            for q in quotes:
                limit = (rules.bridge.hot_quote_validity_hours if q.source == QuoteSource.HOT_MODEL
                         else rules.bridge.pm_quote_max_validity_hours)
                assert (q.valid_until - q.created_at) <= timedelta(hours=limit, minutes=1), q.quote_id
    finally:
        engine.dispose()


def test_handoff_rules_file_is_plain_yaml():
    assert HANDOFF_RULES_PATH.suffix == ".yaml"
    assert "fill-here" not in HANDOFF_RULES_PATH.read_text(encoding="utf-8")
