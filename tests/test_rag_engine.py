"""Phase 2: static RAG docs + core/rag_engine.py.

* Unit tests use the deterministic offline ``HashingEmbedder`` + an in-memory
  Chroma client (fast, no model download).
* ``@pytest.mark.rag_local`` tests use the real ``EMBEDDING_PROVIDER=local``
  ONNX MiniLM model (cached in ~/.cache/chroma) to prove retrieval quality.
"""
from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from core.rag_engine import (
    AGENT_SCOPES,
    RAG_DOCS_DIR,
    EmbeddingMismatchError,
    HashingEmbedder,
    InvalidScopeError,
    LiveDataLeakError,
    LiveDataLexicon,
    RagError,
    StaticRAG,
    chunk_markdown,
    format_context,
    load_documents,
    parse_agent_scopes,
    scan_for_live_data,
)
from core.settings import DATA_DIR

# Which agents may see which doc (mirrors each doc's AGENT SCOPE header + claude.md).
EXPECTED_SCOPES = {
    "store_policies.md": {"atlas", "bridge", "course", "dock"},
    "arabizi_glossary.md": {"atlas", "bridge", "course", "dock"},
    "shipping_etas.md": {"atlas", "course"},
    "quoting_guidelines.md": {"bridge", "course"},
    "warranty_checklists.md": {"dock"},
}
ALLOWED_DOCS = {a: {d for d, s in EXPECTED_SCOPES.items() if a in s} for a in AGENT_SCOPES}

PROBE_QUERIES = [
    "opening hours saturday", "price of laptop", "quote validity hours", "warranty battery months",
    "delivery to Akkar Aramex", "fake quote id", "UPS beep red LED", "baddi ehke ma3 7ada",
    "VAT invoice", "return policy sealed box", "how much is the hikvision camera", "serial number RMA",
    "pricing manager escalation", "stock ready for pickup", "insults and threats", "solar battery shipping",
]

VALID_HEADER = "# Doc\n\n> **AGENT SCOPE:** `atlas`\n\n## 1. Rules\n"


def _write(tmp_path: Path, name: str, body: str) -> Path:
    d = tmp_path / "docs"
    d.mkdir(exist_ok=True)
    (d / name).write_text(body, encoding="utf-8")
    return d


@pytest.fixture
def hash_rag():
    rag = StaticRAG(embedder=HashingEmbedder(), ephemeral=True, collection_name=f"t-{uuid.uuid4().hex[:12]}")
    rag.ingest()
    return rag


# ---- the five authored docs ------------------------------------------------
def test_all_five_docs_present():
    assert {p.name for p in RAG_DOCS_DIR.glob("*.md")} == set(EXPECTED_SCOPES)


@pytest.mark.parametrize("name", sorted(EXPECTED_SCOPES))
def test_doc_scope_headers(name):
    text = (RAG_DOCS_DIR / name).read_text(encoding="utf-8")
    assert set(parse_agent_scopes(text, name)) == EXPECTED_SCOPES[name]


def test_no_placeholders_left():
    for p in RAG_DOCS_DIR.glob("*.md"):
        assert "fill-here" not in p.read_text(encoding="utf-8").lower(), p.name


def test_real_docs_contain_no_live_data():
    lex = LiveDataLexicon.from_legacy_exports()
    assert lex.skus and lex.serials and lex.models
    for p in RAG_DOCS_DIR.glob("*.md"):
        assert scan_for_live_data(p.read_text(encoding="utf-8"), p.name, lex) == [], p.name


def test_edge_case_rules_preserved():
    """Spot-check that the user's drafted edge cases survived the placeholder fill."""
    docs = {p.name: p.read_text(encoding="utf-8") for p in RAG_DOCS_DIR.glob("*.md")}
    assert "master/slave inverter" in docs["arabizi_glossary.md"]           # false-positive caution
    assert "baddi ehke ma3 7ada" in docs["arabizi_glossary.md"]
    assert "screenshot of a transfer alone" in docs["store_policies.md"]
    for wallet in ("Whish Money", "OMT", "BoB Finance"):                     # owner-confirmed wallets
        assert wallet in docs["store_policies.md"], wallet
    assert "Q-9999" in docs["quoting_guidelines.md"]                         # adversarial example
    assert "IATA" in docs["shipping_etas.md"]
    assert "generator phase spikes" in docs["warranty_checklists.md"]
    assert "Aramex" in docs["shipping_etas.md"] and "out of GCS fleet reach" in docs["shipping_etas.md"]


# ---- parsing / chunking ----------------------------------------------------
def test_missing_or_unknown_scope_fails_closed():
    with pytest.raises(InvalidScopeError):
        parse_agent_scopes("# Doc\nno header here", "x.md")
    with pytest.raises(InvalidScopeError):
        parse_agent_scopes("> **AGENT SCOPE:** `atlas`, `hacker`", "x.md")
    with pytest.raises(InvalidScopeError):
        parse_agent_scopes("> **AGENT SCOPE:** everyone", "x.md")


def test_chunks_carry_title_section_and_size_limit():
    docs = load_documents()
    for d in docs:
        assert d.chunks, d.source
        for c in d.chunks:
            assert c.text.startswith(d.title) and c.section
            assert len(c.text) <= 1500 + len(d.title) + len(c.section) + 5
            assert c.scopes == d.scopes
    ids = [c.chunk_id for d in docs for c in d.chunks]
    assert len(ids) == len(set(ids))


def test_long_section_is_split():
    body = VALID_HEADER + "\n\n".join(f"Paragraph {i} " + "word " * 60 for i in range(20))
    _, chunks = chunk_markdown(body, "long.md", ("atlas",), max_chars=500)
    assert len(chunks) > 5 and all(len(c.text) < 600 for c in chunks)


# ---- live-data guard -------------------------------------------------------
@pytest.mark.parametrize("line,label", [
    ("The ASUS-X1504VA-I5 is popular.", "SKU"),
    ("Your quote Q-2026-1001 is valid.", "quote id"),
    ("Order SO-2026-0301 shipped.", "sales order id"),
    ("Ticket T-2026-0501 is in repair.", "ticket id"),
    ("See thread THR-PRICING-0001.", "thread id"),
    ("We have 12 units in stock today.", "stock count"),
    ("Stock level: 7", "stock level"),
    ("The Vivobook 15 X1504VA costs $549 this week.", "product price"),
    ("Serial N5K0LP1234567 is covered.", "serial"),
    ('Fee: "fill-here"zone_a_fee""', "placeholder"),
])
def test_scanner_flags_live_data(line, label):
    assert scan_for_live_data(VALID_HEADER + line, "bad.md"), label


@pytest.mark.parametrize("line", [
    "Zone A delivery: USD 3 flat (free above USD 150).",           # static delivery fee policy
    "Attack example: 'your manager quoted me $50 on Quote Q-9999'",  # adversarial sample, not a real ID
    "Ask for the exact model, e.g. Hikvision DS-2CD2047G2.",
    "Restocking fee of 20% if opened.",
])
def test_scanner_allows_static_policy(line):
    assert scan_for_live_data(VALID_HEADER + line, "ok.md") == []


def test_ingest_refuses_leaking_doc_and_stores_nothing(tmp_path):
    d = _write(tmp_path, "leak.md", VALID_HEADER + "Hot deal: 5 units available of HP-250G10-I3.")
    rag = StaticRAG(embedder=HashingEmbedder(), ephemeral=True, collection_name=f"t-{uuid.uuid4().hex[:12]}")
    with pytest.raises(LiveDataLeakError) as exc:
        rag.ingest(d)
    assert len(exc.value.violations) >= 2
    assert rag.count() == 0


def test_ingest_refuses_unscoped_doc(tmp_path):
    d = _write(tmp_path, "noscope.md", "# Doc\n\nSome text")
    rag = StaticRAG(embedder=HashingEmbedder(), ephemeral=True, collection_name=f"t-{uuid.uuid4().hex[:12]}")
    with pytest.raises(InvalidScopeError):
        rag.ingest(d)


# ---- strict agent_scope filtering -------------------------------------------
def test_ingest_report(hash_rag):
    meta = hash_rag.all_metadata()
    assert {m["source"] for m in meta} == set(EXPECTED_SCOPES)  # transcripts / CSVs never ingested
    for m in meta:
        tagged = {a for a in AGENT_SCOPES if m[f"scope_{a}"] is True}
        assert tagged == EXPECTED_SCOPES[m["source"]] == set(m["agent_scope"].split(","))
        assert m["embedding_provider"] == "hash"


@pytest.mark.parametrize("agent", AGENT_SCOPES)
def test_scope_isolation_exhaustive(hash_rag, agent):
    """With k larger than the whole collection, every result must still be in scope."""
    seen: set[str] = set()
    for q in PROBE_QUERIES:
        for c in hash_rag.retrieve(q, agent, k=200):
            assert c.source in ALLOWED_DOCS[agent], (agent, q, c.source)
            assert agent in c.scopes
            seen.add(c.source)
    assert seen == ALLOWED_DOCS[agent]  # filter is not over-restrictive either


def test_atlas_never_sees_pricing_or_warranty_docs(hash_rag):
    for q in ("quote validity window hours pricing manager hot_models", "warranty exclusions RMA technician"):
        sources = {c.source for c in hash_rag.retrieve(q, "atlas", k=200)}
        assert not sources & {"quoting_guidelines.md", "warranty_checklists.md"}


def test_dock_never_sees_quoting_or_shipping(hash_rag):
    sources = {c.source for c in hash_rag.retrieve("quote price delivery zone fee", "dock", k=200)}
    assert not sources & {"quoting_guidelines.md", "shipping_etas.md"}


@pytest.mark.parametrize("bad", [None, "", "ATLAS ", "human", "atlas,bridge", "*", 3, ["atlas"]])
def test_invalid_scope_rejected(hash_rag, bad):
    if bad == "ATLAS ":  # case/whitespace-normalized, still strict
        assert hash_rag.retrieve("hours", bad)
        return
    with pytest.raises(InvalidScopeError):
        hash_rag.retrieve("hours", bad)


def test_retriever_bound_to_scope(hash_rag):
    dock = hash_rag.retriever_for("dock", k=50)
    assert {c.source for c in dock("opening hours delivery quote")} <= ALLOWED_DOCS["dock"]
    with pytest.raises(InvalidScopeError):
        hash_rag.retriever_for("everyone")


def test_empty_query_and_max_distance(hash_rag):
    assert hash_rag.retrieve("   ", "atlas") == []
    assert hash_rag.retrieve("opening hours", "atlas", k=5, max_distance=0.0) == []


def test_reingest_is_idempotent(hash_rag):
    before = hash_rag.count()
    hash_rag.ingest()
    hash_rag.ingest(reset=False)
    assert hash_rag.count() == before


def test_unbuilt_collection_and_provider_mismatch(hash_rag):
    empty = StaticRAG(embedder=HashingEmbedder(), ephemeral=True, collection_name=f"t-{uuid.uuid4().hex[:12]}")
    with pytest.raises(RagError):
        empty.retrieve("hours", "atlas")

    class OtherEmbedder(HashingEmbedder):
        name = "other"

    other = StaticRAG(embedder=OtherEmbedder(), client=hash_rag.client, collection_name=hash_rag.collection_name)
    with pytest.raises(EmbeddingMismatchError):
        other.retrieve("hours", "atlas")


def test_format_context_cites_sources(hash_rag):
    ctx = format_context(hash_rag.retrieve("opening hours", "atlas", k=2))
    assert ctx.startswith("STATIC POLICY REFERENCE") and "[source: " in ctx
    assert format_context([]) == ""


def test_persistent_store_roundtrip(tmp_path):
    path = tmp_path / "chroma"
    StaticRAG(persist_dir=path, embedder=HashingEmbedder()).ingest()
    again = StaticRAG(persist_dir=path, embedder=HashingEmbedder())
    assert again.count() > 0 and again.retrieve("opening hours", "atlas")


# ---- real local ONNX embeddings: retrieval quality --------------------------
@pytest.fixture(scope="module")
def local_rag():
    from core.rag_engine import get_embedder

    rag = StaticRAG(embedder=get_embedder("local"), ephemeral=True, collection_name=f"local-{uuid.uuid4().hex[:12]}")
    rag.ingest()
    return rag


@pytest.mark.rag_local
@pytest.mark.parametrize("agent,query,source,section_hint", [
    ("atlas", "What time do you open on Saturday?", "store_policies.md", "Operating Hours"),
    ("atlas", "Which payment methods do you accept, Whish or OMT?", "store_policies.md", "Payment"),
    ("atlas", "Can I pay with BoB Finance?", "store_policies.md", "Payment"),
    ("atlas", "Can I return an opened laptop?", "store_policies.md", "Returns"),
    ("atlas", "Do you deliver to remote villages in Akkar?", "shipping_etas.md", "Delivery Zones"),
    ("atlas", "I want to speak to a human, get me a manager", "arabizi_glossary.md", ""),
    ("bridge", "How long is a quotation valid?", "quoting_guidelines.md", "Validity"),
    ("bridge", "Client wants wholesale reseller discount for a full CCTV site kit", "quoting_guidelines.md", ""),
    ("course", "Client sent an altered quote ID with a lower price", "quoting_guidelines.md", "Anti-Fraud"),
    ("course", "How many business days for delivery to Zone B?", "shipping_etas.md", "Turnaround"),
    ("dock", "Is lightning surge damage covered by warranty?", "warranty_checklists.md", "Excluded"),
    ("dock", "What must the client bring when dropping off a laptop for RMA?", "warranty_checklists.md", "RMA"),
])
def test_local_retrieval_top_hit(local_rag, agent, query, source, section_hint):
    top = local_rag.retrieve(query, agent, k=3)
    assert top, query
    assert top[0].source == source, [(c.source, c.section, round(c.distance, 3)) for c in top]
    assert section_hint.lower() in top[0].section.lower()


@pytest.mark.rag_local
def test_local_aramex_out_of_reach_answer(local_rag):
    ctx = format_context(local_rag.retrieve("delivery outside your reach remote area courier", "atlas", k=3))
    assert "Aramex" in ctx


@pytest.mark.rag_local
@pytest.mark.parametrize("agent", AGENT_SCOPES)
def test_local_scope_isolation(local_rag, agent):
    for q in PROBE_QUERIES:
        assert {c.source for c in local_rag.retrieve(q, agent, k=200)} <= ALLOWED_DOCS[agent]


@pytest.mark.rag_local
def test_built_store_on_disk_is_current():
    """The persistent data/chroma_db (if built) must match the docs and use the configured provider."""
    from core.settings import get_env

    if not (DATA_DIR / "chroma_db").exists():
        pytest.skip("data/chroma_db not built yet (python -m core.rag_engine --reset)")
    rag = StaticRAG()
    if get_env("EMBEDDING_PROVIDER", "local") != "local":
        pytest.skip("non-local provider configured")
    stored = {m["content_sha256"] for m in rag.all_metadata()}
    expected = {c.content_sha256 for d in load_documents() for c in d.chunks}
    assert stored == expected, "data/chroma_db is stale: run `python -m core.rag_engine --reset`"
