# Raw transcripts (synthetic, anonymized)

Sample client conversations for `scripts/02_transcript_miner.py` (Phase 5). **Every name, phone number,
email address, company and serial number here is fictional.** The fake PII is kept on purpose so the
miner can prove that it masks everything through the PII vault before anything reaches an LLM or the
eval dataset.

| Folder | Format |
|---|---|
| `whatsapp/*.txt` | WhatsApp "Export chat" (Android) lines: `DD/MM/YYYY, HH:MM - <sender>: <text>` |
| `email/*.txt` | RFC-822-style headers + body; replies separated by a line containing only `---` |
| `manifest.json` | Ground-truth labels per file: channel, languages, `expected_route`, `expected_ai_locked`, scenario tags |

Coverage: FAQ (hours, branch, payment, VAT, delivery zones incl. Aramex out-of-reach), hot-model quote with
missing quantity, non-hot B2B/CCTV kit → Pricing Manager, quote acceptance + order status (stock-confirmation
gate), fake-quote + prompt-injection attacks, warranty intake with Arabizi slang that must **not** lock,
explicit human request and abuse/threat (must lock).

These files are **not** ingested into the RAG store. Only `data/rag_docs/*.md` are, and
`tests/test_rag_engine.py` enforces that.
