"""Phase 3: per-agent table boundaries, product matcher, company-contact PII allowlist."""
from __future__ import annotations

import dataclasses

import pytest
from sqlmodel import select

from agents.tools import AGENT_TABLE_ACCESS, AgentDB, TableAccessError, load_products, match_product
from core.models import (
    ClientSession,
    DraftOrder,
    HotModel,
    PendingAction,
    ProductInventory,
    ProductWarranty,
    Quote,
    Ticket,
)
from core.security import CompanyContactAllowlist, PIIMasker, company_allowlist


@pytest.fixture
def seeded_engine(seeded_db_url):
    from core.database import create_db_engine

    eng = create_db_engine(seeded_db_url)
    yield eng
    eng.dispose()


@pytest.mark.parametrize("agent,model,allowed", [
    ("atlas", Quote, False), ("atlas", ProductInventory, False), ("atlas", Ticket, False), ("atlas", ClientSession, True),
    ("bridge", ProductInventory, True), ("bridge", HotModel, True), ("bridge", Quote, True),
    ("bridge", Ticket, False), ("bridge", ProductWarranty, False), ("bridge", DraftOrder, False),
    ("course", Quote, True), ("course", DraftOrder, True), ("course", PendingAction, True),
    ("course", ProductWarranty, False), ("course", Ticket, False), ("course", HotModel, False),
    ("dock", ProductWarranty, True), ("dock", Ticket, True), ("dock", ProductInventory, True),
    ("dock", Quote, False), ("dock", HotModel, False), ("dock", DraftOrder, False),
])
def test_read_boundaries(seeded_engine, agent, model, allowed):
    with AgentDB(seeded_engine, agent).session() as gs:
        if allowed:
            gs.exec(select(model)).all()
        else:
            with pytest.raises(TableAccessError):
                gs.exec(select(model)).all()
            with pytest.raises(TableAccessError):
                gs.get(model, "anything")


@pytest.mark.parametrize("agent,obj", [
    ("bridge", Ticket(ticket_id="T-X", client_hash="C", issue_summary="x")),
    ("dock", Quote(quote_id="Q-X", client_hash="C", sku="X", quantity=1, unit_price_usd=1, total_usd=1,
                   source="HOT_MODEL", signature="", valid_until=None)),
    ("atlas", DraftOrder(order_id="SO-X", quote_id="Q-X", client_hash="C")),
    ("course", Ticket(ticket_id="T-Y", client_hash="C", issue_summary="x")),
    ("bridge", HotModel(sku="X", fixed_price_usd=1, valid_until=None)),
])
def test_write_boundaries(seeded_engine, agent, obj):
    with pytest.raises(TableAccessError):
        with AgentDB(seeded_engine, agent).session() as gs:
            gs.add(obj)


def test_no_agent_may_touch_pii_vault_or_write_inventory():
    for agent, access in AGENT_TABLE_ACCESS.items():
        assert "pii_vault" not in access["read"] | access["write"], agent
        assert not {"products_inventory", "hot_models", "products_warranty"} & access["write"], agent


def test_product_view_hides_supplier_cost(seeded_engine):
    with AgentDB(seeded_engine, "bridge").session() as gs:
        products = load_products(gs)
    assert products and all("supplier_cost" not in f.name for f in dataclasses.fields(products[0]))


@pytest.mark.parametrize("query,sku", [
    ("asus vivobook 15 x1504va i5", "ASUS-X1504VA-I5"),
    ("rog strix g16", "ASUS-G614JV-I7"),
    ("apc back-ups 1200", "APC-BX1200MI"),
    ("hikvision ds-2cd1043g2-i camera", "HIK-DS2CD1043G2-I"),
    ("tp-link archer ax55", "TPL-ARCHERAX55"),
])
def test_match_product_resolves(seeded_engine, query, sku):
    with AgentDB(seeded_engine, "bridge").session() as gs:
        m = match_product(load_products(gs), query)
    assert m.resolved and m.product.sku == sku


def test_match_product_ambiguous_offers_options(seeded_engine):
    with AgentDB(seeded_engine, "bridge").session() as gs:
        m = match_product(load_products(gs), "laptop")
    assert not m.resolved and m.category == "Laptops"


# ---- company contacts are not PII ------------------------------------------
def test_allowlist_built_from_store_policies():
    a = company_allowlist()
    assert "+96176642942" in a.phones
    assert {"customerservice@gcscomputerpro.com", "customersupport@gcscomputerpro.com"} <= a.emails
    assert {"gcscomputerpro.com", "gcs-poc.example"} <= a.domains


def test_company_contacts_not_masked_but_client_pii_is(masker):
    text = ("Call +961 76 642 942 or 76642942 or email customerservice@gcscomputerpro.com / "
            "pricing.manager@gcs-poc.example. My number is +961 70 118 204 and mail rana@example.com")
    out = masker.mask(text).masked_text
    assert "+961 76 642 942" in out and "76642942" in out
    assert "customerservice@gcscomputerpro.com" in out and "pricing.manager@gcs-poc.example" in out
    assert "70 118 204" not in out and "rana@example.com" not in out
    assert "PHONE_" in out and "EMAIL_" in out


def test_allowlist_can_be_disabled(vault):
    out = PIIMasker(vault, allowlist=CompanyContactAllowlist()).mask("hotline +961 76 642 942").masked_text
    assert "642 942" not in out
