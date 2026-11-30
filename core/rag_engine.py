"""Static-only RAG: ChromaDB ingestion + strictly agent-scoped retrieval.

Design rules (see README section 7):
* Only ``data/rag_docs/*.md`` tribal-knowledge docs are ingested. Live stock,
  prices, quotes, orders and tickets ALWAYS come from SQLite tools, never RAG.
* Every doc declares its audience in a header line
  ``> **AGENT SCOPE:** `atlas` ..., `bridge` ...``. A doc without a valid scope
  is rejected (fail closed).
* Before anything is written to Chroma, every doc passes a live-data leak scan
  (SKUs, sold serials, quote/order/ticket/thread IDs, stock counts, product +
  price on the same line, unfilled ``fill-here`` placeholders). One violation
  aborts the whole ingest.
* Each chunk stores one boolean per agent (``scope_atlas`` ...). Retrieval
  ALWAYS applies a ``where={"scope_<agent>": True}`` filter; there is no
  unscoped query API. Results are re-checked after the query (defense in depth).
* Embeddings are computed here and passed explicitly to Chroma, so providers are
  swappable: ``EMBEDDING_PROVIDER=local`` (Chroma ONNX all-MiniLM-L6-v2,
  offline), ``gemini`` (Gemini embeddings API), ``hash`` (deterministic, offline,
  for unit tests only). The provider is recorded on the collection and a
  mismatch at query time raises instead of returning garbage.

CLI:
    python -m core.rag_engine --reset                      # (re)build data/chroma_db
    python -m core.rag_engine --agent atlas --query "opening hours on saturday"
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence

from core.settings import DATA_DIR, PROJECT_ROOT, get_env

__all__ = [
    # main entry points
    "StaticRAG", "get_rag", "format_context", "RetrievedChunk", "IngestReport",
    # helpers / embedders
    "get_embedder", "LocalOnnxEmbedder", "GeminiEmbedder", "HashingEmbedder",
    "load_documents", "parse_agent_scopes", "chunk_markdown", "scan_for_live_data", "LiveDataLexicon",
    "validate_scope", "AGENT_SCOPES", "RAG_DOCS_DIR",
    # errors
    "RagError", "InvalidScopeError", "LiveDataLeakError", "ScopeViolationError", "EmbeddingMismatchError",
]

AGENT_SCOPES: tuple[str, ...] = ("atlas", "bridge", "course", "dock")
RAG_DOCS_DIR: Path = DATA_DIR / "rag_docs"
LEGACY_DIR: Path = DATA_DIR / "legacy_exports"
COLLECTION_NAME = "gcs_static_kb"
DEFAULT_MAX_CHUNK_CHARS = 1500

Embedder = Callable[[list[str]], list[list[float]]]


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------
class RagError(RuntimeError):
    pass


class InvalidScopeError(ValueError):
    """Unknown/missing agent scope on a query or in a doc header."""


class LiveDataLeakError(ValueError):
    """A RAG doc contains live data (stock, prices, IDs) or an unfilled placeholder."""

    def __init__(self, violations: list[str]):
        self.violations = violations
        super().__init__("live data / placeholder found in static RAG docs:\n  - " + "\n  - ".join(violations))


class ScopeViolationError(RagError):
    """A retrieved chunk is not tagged for the requesting agent (should be impossible)."""


class EmbeddingMismatchError(RagError):
    pass


def validate_scope(agent_scope: object) -> str:
    if not isinstance(agent_scope, str) or agent_scope.strip().lower() not in AGENT_SCOPES:
        raise InvalidScopeError(f"agent_scope must be one of {AGENT_SCOPES}, got {agent_scope!r}")
    return agent_scope.strip().lower()


# --------------------------------------------------------------------------
# Markdown parsing & chunking
# --------------------------------------------------------------------------
_SCOPE_LINE = re.compile(r"AGENT\s+SCOPE\s*:?\**\s*:?(.*)$", re.IGNORECASE | re.MULTILINE)
_BACKTICK = re.compile(r"`([^`]+)`")
_HEADING = re.compile(r"^(#{1,3})\s+(.*\S)\s*$")


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    source: str
    doc_title: str
    section: str
    text: str
    scopes: tuple[str, ...]
    chunk_index: int

    @property
    def content_sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


@dataclass
class StaticDoc:
    source: str
    title: str
    scopes: tuple[str, ...]
    text: str
    chunks: list[Chunk] = field(default_factory=list)


def parse_agent_scopes(markdown: str, source: str = "<doc>") -> tuple[str, ...]:
    """Agents named in backticks on the ``AGENT SCOPE`` header line (fail closed)."""
    m = _SCOPE_LINE.search(markdown)
    if not m:
        raise InvalidScopeError(f"{source}: missing '> **AGENT SCOPE:**' header line")
    found = [t.strip().lower() for t in _BACKTICK.findall(m.group(1))]
    scopes = tuple(s for s in AGENT_SCOPES if s in found)
    unknown = sorted(set(found) - set(AGENT_SCOPES))
    if unknown:
        raise InvalidScopeError(f"{source}: unknown agent scope(s) {unknown}")
    if not scopes:
        raise InvalidScopeError(f"{source}: AGENT SCOPE line names no known agent")
    return scopes


def _split_long(body: str, max_chars: int) -> list[str]:
    if len(body) <= max_chars:
        return [body]
    parts, current = [], ""
    for para in re.split(r"\n\s*\n", body):
        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= max_chars:
            current = candidate
            continue
        if current:
            parts.append(current)
        # A single paragraph/table longer than max_chars: split on lines.
        while len(para) > max_chars:
            cut = para.rfind("\n", 0, max_chars)
            cut = cut if cut > 0 else max_chars
            parts.append(para[:cut])
            para = para[cut:].lstrip("\n")
        current = para
    if current:
        parts.append(current)
    return parts


def chunk_markdown(markdown: str, source: str, scopes: Sequence[str],
                   max_chars: int = DEFAULT_MAX_CHUNK_CHARS) -> tuple[str, list[Chunk]]:
    """Split on ``#``/``##``/``###`` headings; each chunk is prefixed with its title + section path."""
    title = source
    sections: list[tuple[str, list[str]]] = [("Overview", [])]
    h2 = ""
    for line in markdown.splitlines():
        m = _HEADING.match(line)
        if m:
            level, text = len(m.group(1)), m.group(2).strip()
            if level == 1:
                title = text
                continue
            if level == 2:
                h2 = text
                sections.append((text, []))
            else:
                sections.append((f"{h2} > {text}" if h2 else text, []))
            continue
        sections[-1][1].append(line)

    chunks: list[Chunk] = []
    for section, lines in sections:
        body = "\n".join(lines).strip().strip("-").strip()
        if not body:
            continue
        for part in _split_long(body, max_chars):
            idx = len(chunks)
            chunks.append(Chunk(
                chunk_id=f"{source}::{idx:03d}",
                source=source,
                doc_title=title,
                section=section,
                text=f"{title} | {section}\n\n{part.strip()}",
                scopes=tuple(scopes),
                chunk_index=idx,
            ))
    return title, chunks


# --------------------------------------------------------------------------
# Live-data leak scanner
# --------------------------------------------------------------------------
_LIVE_PATTERNS: dict[str, re.Pattern[str]] = {
    "quote id": re.compile(r"\bQ-\d{4}-\d{3,}\b"),
    "sales order id": re.compile(r"\bSO-\d{4}-\d{3,}\b"),
    "ticket id": re.compile(r"\bT-\d{4}-\d{3,}\b"),
    "email thread id": re.compile(r"\bTHR-[A-Z]+-\d+\b"),
    "stock count": re.compile(
        r"\b\d+\s*(?:x\s*)?(?:units?|pcs|pieces|items|boxes|rolls)\s+(?:are\s+|is\s+)?"
        r"(?:currently\s+)?(?:in\s+stock|available|left|remaining|on\s+hand)\b", re.IGNORECASE),
    "stock level": re.compile(r"\b(?:in\s+stock|stock\s+level|qty\s+available|on\s+hand)\s*[:=]\s*\d+", re.IGNORECASE),
    "unfilled placeholder": re.compile(r"fill-here", re.IGNORECASE),
}
_MONEY = re.compile(r"(?:\$\s?\d|\bUSD\s?\d|\d[\d,.]*\s?(?:\$|USD\b|US\$))", re.IGNORECASE)


@dataclass(frozen=True)
class LiveDataLexicon:
    """Identifiers that only exist in live/legacy data and must never appear in RAG docs."""

    skus: frozenset[str]
    models: frozenset[str]
    serials: frozenset[str]

    @classmethod
    def from_legacy_exports(cls, legacy_dir: Path = LEGACY_DIR) -> "LiveDataLexicon":
        def rows(name: str) -> list[dict[str, str]]:
            path = legacy_dir / name
            if not path.exists():
                return []
            with open(path, newline="", encoding="utf-8") as fh:
                return list(csv.DictReader(fh))

        inv = rows("inventory.csv")
        return cls(
            skus=frozenset(r["sku"] for r in inv),
            models=frozenset(r["model"] for r in inv if len(r["model"]) >= 5),
            serials=frozenset(r["serial_number"] for r in rows("warranty_registry.csv")),
        )


def _contains_term(haystack_lower: str, term: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(term.lower())}(?![\w-])", haystack_lower) is not None


def scan_for_live_data(markdown: str, source: str, lexicon: Optional[LiveDataLexicon] = None) -> list[str]:
    """Return human-readable violations (empty list == clean static doc)."""
    lexicon = lexicon or LiveDataLexicon.from_legacy_exports()
    violations: list[str] = []
    for lineno, line in enumerate(markdown.splitlines(), start=1):
        low = line.lower()
        where = f"{source}:{lineno}"
        for label, pat in _LIVE_PATTERNS.items():
            m = pat.search(line)
            if m:
                violations.append(f"{where}: {label} {m.group(0)!r}")
        for sku in lexicon.skus:
            if _contains_term(low, sku):
                violations.append(f"{where}: inventory SKU {sku!r}")
        for serial in lexicon.serials:
            if _contains_term(low, serial):
                violations.append(f"{where}: sold serial number {serial!r}")
        if _MONEY.search(line):
            for model in lexicon.models:
                if _contains_term(low, model):
                    violations.append(f"{where}: product price ({model!r} with an amount on the same line)")
    return violations


# --------------------------------------------------------------------------
# Loading docs
# --------------------------------------------------------------------------
def load_documents(docs_dir: Path = RAG_DOCS_DIR, lexicon: Optional[LiveDataLexicon] = None,
                   max_chars: int = DEFAULT_MAX_CHUNK_CHARS) -> list[StaticDoc]:
    """Parse, scope-check and leak-scan every ``*.md`` doc. Raises before anything is stored."""
    docs_dir = Path(docs_dir)
    paths = sorted(p for p in docs_dir.glob("*.md") if p.is_file())
    if not paths:
        raise RagError(f"no markdown docs found in {docs_dir}")
    lexicon = lexicon or LiveDataLexicon.from_legacy_exports()

    docs, violations = [], []
    for path in paths:
        text = path.read_text(encoding="utf-8")
        scopes = parse_agent_scopes(text, path.name)
        violations += scan_for_live_data(text, path.name, lexicon)
        title, chunks = chunk_markdown(text, path.name, scopes, max_chars=max_chars)
        docs.append(StaticDoc(source=path.name, title=title, scopes=scopes, text=text, chunks=chunks))
    if violations:
        raise LiveDataLeakError(violations)
    return docs


# --------------------------------------------------------------------------
# Embedding providers
# --------------------------------------------------------------------------
class HashingEmbedder:
    """Deterministic offline embedder (word unigrams + char trigrams). Unit tests only."""

    name = "hash"

    def __init__(self, dim: int = 384):
        self.dim = dim

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        words = re.findall(r"[a-z0-9]+", text.lower())
        feats = words + [w[i:i + 3] for w in words for i in range(max(1, len(w) - 2))]
        for f in feats:
            h = int.from_bytes(hashlib.md5(f.encode()).digest()[:4], "little")
            v[h % self.dim] += 1.0 if (h >> 31) & 1 else -1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    def __call__(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]


class LocalOnnxEmbedder:
    """Chroma's bundled ONNX all-MiniLM-L6-v2 (384-d). Model cached in ~/.cache/chroma."""

    name = "local"

    def __init__(self):
        from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2

        self._ef = ONNXMiniLM_L6_V2()

    def __call__(self, texts: list[str]) -> list[list[float]]:
        return [[float(x) for x in v] for v in self._ef(texts)]


class GeminiEmbedder:
    """Gemini embeddings API via langchain-google-genai (uses GOOGLE_API_KEY, consumes quota)."""

    name = "gemini"

    def __init__(self, model: Optional[str] = None):
        from langchain_google_genai import GoogleGenerativeAIEmbeddings

        self._emb = GoogleGenerativeAIEmbeddings(
            model=model or get_env("GEMINI_EMBEDDING_MODEL", "models/gemini-embedding-001"))

    def __call__(self, texts: list[str]) -> list[list[float]]:
        return self._emb.embed_documents(texts)


def get_embedder(provider: Optional[str] = None) -> Embedder:
    provider = (provider or get_env("EMBEDDING_PROVIDER", "local")).strip().lower()
    if provider == "local":
        return LocalOnnxEmbedder()
    if provider == "gemini":
        return GeminiEmbedder()
    if provider == "hash":
        return HashingEmbedder()
    raise ValueError(f"unknown EMBEDDING_PROVIDER {provider!r} (local | gemini | hash)")


# --------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class RetrievedChunk:
    text: str
    source: str
    section: str
    distance: float
    scopes: tuple[str, ...]


@dataclass(frozen=True)
class IngestReport:
    documents: int
    chunks: int
    chunks_per_scope: dict[str, int]
    sources: tuple[str, ...]


def _chroma_settings():
    from chromadb.config import Settings

    return Settings(anonymized_telemetry=False, allow_reset=True)


def _resolve_dir(path: Optional[str | Path]) -> Path:
    p = Path(path or get_env("CHROMA_DIR", "./data/chroma_db"))
    return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()


class StaticRAG:
    """Scoped static knowledge base. Use :meth:`retrieve` or :meth:`retriever_for`."""

    def __init__(self, persist_dir: Optional[str | Path] = None, embedder: Optional[Embedder] = None,
                 collection_name: str = COLLECTION_NAME, client=None, ephemeral: bool = False):
        import chromadb

        self.embedder: Embedder = embedder or get_embedder()
        self.embedding_provider: str = getattr(self.embedder, "name", type(self.embedder).__name__)
        self.collection_name = collection_name
        if client is not None:
            self.client = client
        elif ephemeral:
            self.client = chromadb.EphemeralClient(settings=_chroma_settings())
        else:
            self.persist_dir = _resolve_dir(persist_dir)
            self.persist_dir.mkdir(parents=True, exist_ok=True)
            self.client = chromadb.PersistentClient(path=str(self.persist_dir), settings=_chroma_settings())

    # -- ingestion -----------------------------------------------------------
    def ingest(self, docs_dir: Path = RAG_DOCS_DIR, reset: bool = True,
               lexicon: Optional[LiveDataLexicon] = None) -> IngestReport:
        docs = load_documents(docs_dir, lexicon=lexicon)  # raises on any violation, before touching Chroma
        chunks = [c for d in docs for c in d.chunks]

        if reset:
            try:
                self.client.delete_collection(self.collection_name)
            except Exception:  # noqa: BLE001 - collection may not exist yet
                pass
        col = self.client.get_or_create_collection(
            self.collection_name,
            embedding_function=None,
            configuration={"hnsw": {"space": "cosine"}},
            metadata={"embedding_provider": self.embedding_provider, "kind": "static_rag_only"},
        )
        col.upsert(
            ids=[c.chunk_id for c in chunks],
            documents=[c.text for c in chunks],
            embeddings=self.embedder([c.text for c in chunks]),
            metadatas=[self._metadata(c) for c in chunks],
        )
        per_scope = {s: sum(1 for c in chunks if s in c.scopes) for s in AGENT_SCOPES}
        return IngestReport(len(docs), len(chunks), per_scope, tuple(d.source for d in docs))

    def _metadata(self, c: Chunk) -> dict:
        md = {
            "source": c.source,
            "doc_title": c.doc_title,
            "section": c.section,
            "chunk_index": c.chunk_index,
            "agent_scope": ",".join(c.scopes),
            "content_sha256": c.content_sha256,
            "embedding_provider": self.embedding_provider,
        }
        md.update({f"scope_{s}": s in c.scopes for s in AGENT_SCOPES})
        return md

    # -- retrieval -----------------------------------------------------------
    def _collection(self):
        try:
            col = self.client.get_collection(self.collection_name)
        except Exception as exc:  # noqa: BLE001
            raise RagError(f"collection {self.collection_name!r} not built; run `python -m core.rag_engine --reset`") from exc
        stored = (col.metadata or {}).get("embedding_provider")
        if stored and stored != self.embedding_provider:
            raise EmbeddingMismatchError(
                f"collection was built with {stored!r} embeddings but EMBEDDING_PROVIDER is "
                f"{self.embedding_provider!r}; rebuild with `python -m core.rag_engine --reset`")
        return col

    def count(self) -> int:
        try:
            return self._collection().count()
        except RagError:
            return 0

    def retrieve(self, query: str, agent_scope: str, k: int = 4,
                 max_distance: Optional[float] = None) -> list[RetrievedChunk]:
        """Top-k static chunks visible to ``agent_scope`` (mandatory metadata filter)."""
        scope = validate_scope(agent_scope)
        if not isinstance(query, str) or not query.strip():
            return []
        if k < 1:
            raise ValueError("k must be >= 1")
        col = self._collection()
        res = col.query(
            query_embeddings=self.embedder([query]),
            n_results=k,
            where={f"scope_{scope}": True},
            include=["documents", "metadatas", "distances"],
        )
        out: list[RetrievedChunk] = []
        for doc, md, dist in zip(res["documents"][0], res["metadatas"][0], res["distances"][0]):
            if md.get(f"scope_{scope}") is not True:  # defense in depth
                raise ScopeViolationError(f"chunk from {md.get('source')} leaked into scope {scope!r}")
            if max_distance is not None and dist > max_distance:
                continue
            out.append(RetrievedChunk(doc, md["source"], md["section"], float(dist),
                                      tuple(md["agent_scope"].split(","))))
        return out

    def retriever_for(self, agent_scope: str, k: int = 4) -> Callable[[str], list[RetrievedChunk]]:
        """Bind a retriever to one agent (what the Phase 3 agent tools receive)."""
        scope = validate_scope(agent_scope)
        return lambda query: self.retrieve(query, scope, k=k)

    def all_metadata(self) -> list[dict]:
        return self._collection().get(include=["metadatas"])["metadatas"]


def format_context(chunks: Iterable[RetrievedChunk]) -> str:
    """Render retrieved chunks for an LLM prompt, with citations and the static-only disclaimer."""
    blocks = [f"[source: {c.source} | {c.section}]\n{c.text}" for c in chunks]
    if not blocks:
        return ""
    return ("STATIC POLICY REFERENCE (not live stock, prices, quotes, orders or tickets):\n\n"
            + "\n\n---\n\n".join(blocks))


_default_rag: Optional[StaticRAG] = None


def get_rag() -> StaticRAG:
    """Process-wide persistent store at CHROMA_DIR; auto-builds on first use if empty."""
    global _default_rag
    if _default_rag is None:
        rag = StaticRAG()
        if rag.count() == 0:
            rag.ingest()
        _default_rag = rag
    return _default_rag


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build / query the static scoped RAG store")
    parser.add_argument("--reset", action="store_true", help="rebuild the collection from data/rag_docs")
    parser.add_argument("--docs-dir", default=str(RAG_DOCS_DIR))
    parser.add_argument("--agent", choices=AGENT_SCOPES, help="agent scope for --query")
    parser.add_argument("--query", help="query text")
    parser.add_argument("-k", type=int, default=3)
    args = parser.parse_args(argv)

    rag = StaticRAG()
    if args.reset or rag.count() == 0:
        report = rag.ingest(Path(args.docs_dir))
        print(f"Ingested {report.documents} docs -> {report.chunks} chunks into {rag.persist_dir}")
        print("Chunks visible per agent:", report.chunks_per_scope)
    if args.query:
        if not args.agent:
            parser.error("--query requires --agent (no unscoped retrieval)")
        for i, c in enumerate(rag.retrieve(args.query, args.agent, k=args.k), 1):
            first = c.text.split("\n\n", 1)[-1][:160].replace("\n", " ")
            print(f"{i}. d={c.distance:.3f}  {c.source} | {c.section}\n   {first}...")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
