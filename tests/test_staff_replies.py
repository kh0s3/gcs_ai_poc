"""Phase 4: deterministic staff-reply parsing (pricing, stock, technician) - no LLM involved."""
from __future__ import annotations

import pytest

from agents.staff_replies import (
    client_safe_text,
    parse_pricing_reply,
    parse_stock_reply,
    parse_tech_reply,
    strip_quoted,
)
from core.models import TicketStatus


def test_strip_quoted_drops_history_and_signature():
    body = ("Approved, unit price USD 1450.\n\nBest regards,\nNadine\nPricing\n\n"
            "On Mon, 1 Dec 2026, gcs-ai-assistant wrote:\n> validity (max 336 h)")
    assert strip_quoted(body) == "Approved, unit price USD 1450."
    assert strip_quoted("Thanks, ready for pickup") == "Thanks, ready for pickup"  # inline thanks is content
    assert strip_quoted("ok\n-----Original Message-----\nprice 1") == "ok"


@pytest.mark.parametrize("body,unit,total,validity,declined", [
    ("APPROVED unit price USD 1,450, valid 72h", 1450.0, None, 72, False),
    ("price: 1450$ validity 3 days", 1450.0, None, 72, False),
    ("ok - $1,299.50 per unit, valid for 1 week", 1299.5, None, 168, False),
    ("Prix unitaire 980 USD, validité 5 jours", 980.0, None, 120, False),
    ("total 4,350 USD for the lot", None, 4350.0, None, False),
    ("Approved at 1450 USD", 1450.0, None, None, False),
    ("Declined - cannot quote below cost", None, None, None, True),
    ("not approved, price 1450 too low", 1450.0, None, None, True),
])
def test_parse_pricing(body, unit, total, validity, declined):
    d = parse_pricing_reply(body)
    assert (d.unit_price, d.total, d.validity_hours, d.declined) == (unit, total, validity, declined)


def test_pricing_ignores_numbers_in_quoted_request():
    d = parse_pricing_reply("Approved.\n\n> Please reply with the approved unit price, total and validity (max 336 h).\n"
                            "> Quantity: 3 | Stock: 1 | USD 999")
    assert not d.has_price and d.validity_hours is None


def test_pricing_two_bare_amounts_are_ambiguous():
    assert not parse_pricing_reply("could be 1400 USD or 1500 USD").has_price


def test_pricing_eta_and_sku():
    d = parse_pricing_reply("SKU: dell-r250-e2314 unit price 1450 USD. Procurement says ETA 2 weeks.")
    assert d.sku == "DELL-R250-E2314" and d.unit_price == 1450 and d.eta_days == 14
    assert parse_pricing_reply("available in 10 days").eta_days == 10


@pytest.mark.parametrize("body,event,eta", [
    ("READY for pickup", "ready", None),
    ("Thanks, ready for pickup", "ready", None),
    ("jehez l order", "ready", None),
    ("Commande prête", "ready", None),
    ("ready in 3 days", "delayed", 3),
    ("Not ready yet, new ETA 2 days", "delayed", 2),
    ("delayed by supplier, ETA 1 week", "delayed", 7),
    ("Dispatched with Aramex this morning", "dispatched", None),
    ("out for delivery", "dispatched", None),
    ("delivered and signed", "delivered", None),
    ("checking with the warehouse", "note", None),
])
def test_parse_stock(body, event, eta):
    d = parse_stock_reply(body)
    assert (d.event, d.eta_days) == (event, eta)


def test_parse_tech_strips_internal_notes_and_confidential_lines():
    d = parse_tech_reply("STATUS: IN_REPAIR\nDiagnosis: failed battery pack\n"
                         "CLIENT: We are replacing the battery, expect it ready in 3 days.\n"
                         "INTERNAL: supplier cost of RBC7 is 60 USD, margin ok")
    assert d.status is TicketStatus.IN_REPAIR and not d.rma_authorized and d.eta_days == 3
    assert d.diagnosis == "failed battery pack" and d.stripped_internal
    assert d.client_text == "We are replacing the battery, expect it ready in 3 days."
    assert "supplier" not in d.client_text and "margin" not in d.client_text


def test_parse_tech_internal_block_and_staff_emails():
    d = parse_tech_reply("RMA approved - unit will be swapped, ETA 5 days.\n--- internal ---\n"
                         "Distributor ref 8841, ping tech.power@gcs-poc.example")
    assert d.status is TicketStatus.RMA_APPROVED and d.rma_authorized and d.eta_days == 5
    assert "8841" not in d.client_text and "@" not in d.client_text and d.final


@pytest.mark.parametrize("body,status,rma", [
    ("RMA denied: physical damage (burn marks).", TicketStatus.IN_REPAIR, False),
    ("Fixed - ready for pickup", TicketStatus.RESOLVED, False),
    ("replacement authorized by distributor", TicketStatus.RMA_APPROVED, True),
    ("status: resolved\nCLIENT: all good", TicketStatus.RESOLVED, False),
    ("still testing, will update tomorrow", TicketStatus.IN_REPAIR, False),
    ("INTERNAL: RMA approved by distributor (not yet told)\nCLIENT: still under review", TicketStatus.IN_REPAIR, False),
])
def test_parse_tech_status(body, status, rma):
    d = parse_tech_reply(body)
    assert (d.status, d.rma_authorized) == (status, rma)


def test_client_section_wins_over_free_text():
    text, stripped = client_safe_text("swapped the PSU, bench ok, charge 45 USD labour\nCLIENT: Your PC is fixed.")
    assert text == "Your PC is fixed." and stripped
