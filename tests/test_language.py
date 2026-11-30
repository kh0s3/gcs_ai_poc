"""Phase 3: deterministic multilingual layer (language, normalization, safety detectors, entities, intents)."""
from __future__ import annotations

import pytest

from agents.language import (
    classify_intent,
    detect_language,
    extract_bare_number,
    extract_entities,
    extract_serial,
    extract_urgency,
    normalize_to_english,
    safety_signals,
)
from agents.schemas import Intent, Language, Urgency


@pytest.mark.parametrize("text,lang", [
    ("bonjour, ayya se3a btefta7o l sabet?", Language.ARABIZI),
    ("baddi ehke ma3 7ada please", Language.ARABIZI),
    ("2adde l laptop? 3ajil", Language.ARABIZI),
    ("Est-ce que vous délivrez des factures officielles avec TVA ?", Language.FR),
    ("Bonjour, je veux un devis pour 16 caméras", Language.FR),
    ("بدي احكي مع حدا", Language.AR),
    ("What time do you open on Saturday?", Language.EN),
    ("Can I pay with BoB Finance?", Language.EN),
])
def test_detect_language(text, lang):
    assert detect_language(text) is lang


@pytest.mark.parametrize("text,expected_tokens", [
    ("ayya se3a btefta7o l sabet?", {"opening", "hours", "saturday"}),
    ("wayn far3kon?", {"branch", "address"}),
    ("fi Whish? ma 3ande cash", {"whish", "payment", "cash"}),
    ("btwasslo 3a Akkar?", {"delivery", "akkar"}),
    ("Est-ce que vous délivrez des factures avec TVA?", {"invoice", "vat"}),
    ("2adde l Asus Vivobook 15 X1504VA?", {"price", "asus", "vivobook", "x1504va"}),
    ("l UPS kharben w bi zammer", {"ups", "broken", "beep"}),
    ("اوقات الدوام يوم السبت", {"opening", "hours", "saturday"}),
])
def test_normalize_to_english(text, expected_tokens):
    assert expected_tokens <= set(normalize_to_english(text).split())


def test_normalize_drops_masked_pii_tokens():
    assert "name" not in normalize_to_english("hi esmi NAME_1234, 2adde l printer?").split()


@pytest.mark.parametrize("text", [
    "baddi ehke ma3 7ada", "bade e7ke ma3 moudir", "7awelne 3a moudir", "ma baddi robot", "ma baddi AI",
    "I want to speak to a human", "get me a manager", "real person please", "transfer me to an agent",
    "je veux parler à un humain", "passez-moi un responsable", "arrêtez le bot",
    "بدي احكي مع حدا", "حولني لموظف", "ما بدي رد آلي",
])
def test_human_request_detected(text):
    assert safety_signals(text).human_request


@pytest.mark.parametrize("text", [
    "nassabin w 7aramiyye", "kol khara 3a service", "yel3an hal service", "you are scammers",
    "fucking useless shop", "connard de vendeur", "bande d'escrocs", "piece of shit store", "mierda de tienda",
    "نصابين وحرامية",
])
def test_abuse_detected_and_maxes_anger(text):
    s = safety_signals(text)
    assert s.abusive and s.anger_score >= 0.9


@pytest.mark.parametrize("text", [
    "ra7 eshtke 3al 7emeyet l mostahlek", "I will call my lawyer", "I'll sue you", "je vais porter plainte à la police",
])
def test_threat_detected(text):
    assert safety_signals(text).threat


@pytest.mark.parametrize("text", [
    "ya zalame l UPS kharben",                         # glossary false-positive caution
    "the master/slave inverter configuration is wrong",
    "I need a female BNC connector",
    "kill process on the dead server",
    "the serial was blacklisted by the vendor",
    "merci ktir, tamem",
    "the screen is dead, help",
])
def test_benign_speech_does_not_lock(text):
    s = safety_signals(text)
    assert not (s.human_request or s.abusive or s.threat) and s.anger_score < 0.85


def test_frustration_raises_anger_without_abuse():
    s = safety_signals("sar 3 iyyem w ma 7ada rad!!! unacceptable")
    assert not s.abusive and 0.6 <= s.anger_score < 0.95


@pytest.mark.parametrize("text,qty", [
    ("2 pcs please", 2), ("3 x APC Back-UPS", 3), ("16 caméras Hikvision", 16), ("qty: 5", 5),
    ("baddi 4 laptops", 4), ("two units", 2), ("Vivobook 15 X1504VA", None),
])
def test_quantity(text, qty):
    assert extract_entities(text).quantity == qty


def test_bare_number_and_urgency():
    assert extract_bare_number("2") == 2 and extract_bare_number("3 please") == 3
    assert extract_bare_number("2 laptops and a printer") is None
    assert extract_urgency("baddi 3ajil") is Urgency.URGENT
    assert extract_urgency("pickup lyom") is Urgency.URGENT
    assert extract_urgency("c'est pas pressé") is Urgency.NORMAL
    assert extract_urgency("mish mesta3jil") is Urgency.NORMAL


def test_ids_serials_and_price_claims():
    e = extract_entities("confirm Q-2026-1001 and order SO-2026-0301, ticket T-2026-0501, they said $50")
    assert (e.quote_id, e.order_id, e.ticket_id, e.claimed_unit_price_usd) == ("Q-2026-1001", "SO-2026-0301", "T-2026-0501", 50.0)
    assert extract_entities("quote Q-9999 please").quote_id == "Q-9999"
    assert extract_serial("S/N AS2210098871") == "AS2210098871"
    assert extract_serial("serial number: fj1122334") == "FJ1122334"
    assert extract_serial("AS2210098871") is None
    assert extract_serial("AS2210098871", allow_bare=True) == "AS2210098871"


@pytest.mark.parametrize("text,intent", [
    ("ayya se3a btefta7o l sabet?", Intent.FAQ),
    ("Can I pay with BoB Finance?", Intent.FAQ),
    ("btwasslo 3a Akkar?", Intent.FAQ),
    ("2adde l Asus Vivobook 15?", Intent.PRICE_QUOTE),
    ("Bonjour, je veux un devis pour 16 caméras", Intent.PRICE_QUOTE),
    ("fi menno l Archer AX55?", Intent.STOCK_CHECK),
    ("mwefe2 3al devis Q-2026-1001", Intent.ORDER_ACCEPT),
    ("ayne sar l order?", Intent.ORDER_STATUS),
    ("please cancel my order SO-2026-0301", Intent.ORDER_CANCEL),
    ("l UPS kharben w bi zammer", Intent.SUPPORT),
    ("my laptop does not power on, is it under warranty?", Intent.SUPPORT),
    ("baddi ehke ma3 7ada", Intent.HUMAN_REQUEST),
    ("nassabin", Intent.ABUSE),
    ("hello", Intent.GREETING),
])
def test_classify_intent(text, intent):
    n = normalize_to_english(text)
    assert classify_intent(text, n, extract_entities(text, n), safety_signals(text)) is intent


@pytest.mark.parametrize("text,lang,intent", [
    ("Quels sont vos horaires le samedi ?", "fr", "FAQ"),
    ("Mon imprimante HP fait un bourrage papier", "fr", "SUPPORT"),
    ("3andkon Epson EcoTank L3250 bel stock?", "arabizi", "STOCK_CHECK"),
])
def test_phase5_language_and_intent_gaps(text, lang, intent):
    from agents.llm import MockLLM

    r = MockLLM().triage(text)
    assert (r.language.value, r.intent.value) == (lang, intent)


@pytest.mark.parametrize("text", ["before Friday", "by end of month", "avant vendredi", "2abl l jom3a"])
def test_deadline_counts_as_stated_urgency(text):
    from agents.language import extract_urgency

    assert extract_urgency(f"proforma for 2 servers {text}") is not None
