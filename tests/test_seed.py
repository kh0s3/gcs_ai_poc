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
    assert counts["pending_actions"] == 0 and counts["sessions"] == 0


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
