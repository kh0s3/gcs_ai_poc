"""Deterministic multilingual layer (EN / FR / AR / Lebanese Arabizi).

Used in two ways:
1. **Safety net for every LLM mode** - human-request, abuse/slur and threat
   detection always run, and an LLM result can add a lock but never remove one.
2. **Mock LLM backend** - offline, deterministic triage for the test suite.

Lexicons mirror ``data/rag_docs/arabizi_glossary.md`` (sections 2-5), including
its false-positive cautions ("master/slave inverter", "kill process",
"ya zalame l UPS kharben" must NOT lock).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Optional

from agents.schemas import Entities, Intent, Language, Urgency

# --------------------------------------------------------------------------
# Normalization: Arabizi / French / Arabic -> English search tokens
# (ordered: longer phrases first)
# --------------------------------------------------------------------------
_PHRASES: list[tuple[str, str]] = [
    # FAQ
    (r"ayya se3a|ay se3a|aya sa3a|ayy sa3a|adde(?:sh)? l dawam|shu l dawam|horaires?|heures? d'ouverture|اوقات الدوام|أوقات الدوام|ايمتى بتفتحو|إيمتى بتفتحو", "opening hours"),
    (r"btefta7o|bteftaho|bteftahou|fet7in|fet7ine|vous ouvrez|ouvert(?:s)?|بتفتحو|مفتوح", "open opening hours"),
    (r"btsakro|btsakkro|fermez|fermé|بتسكرو", "close opening hours"),
    (r"\bl ?sabet\b|\bsebt\b|samedi|السبت", "saturday"),
    (r"\bl ?a7ad\b|dimanche|الأحد|الاحد", "sunday"),
    (r"wayn far3kon|wen far3kon|ayn far3kon|wayn ma7alkon|wayn el ma7al|wayn mahallkon|o[uù] [eê]tes[- ]vous|votre adresse|adresse|وين فرعكن|وين محلكن|العنوان", "branch address location"),
    (r"btwasslo|btwaslo|btwasslu|twasslo|tewsil|tawsil|vous livrez|livraison|livrer|توصيل|بتوصلو", "delivery shipping zones"),
    (r"fatora|factures?|فاتورة", "invoice"),
    (r"\btva\b", "vat"),
    (r"rje3|erja3|bta3mlo retour|retour|rembourse(?:ment|r)?|échange|استرجاع|ترجيع", "return refund exchange policy"),
    (r"\bwhish(?: money)?\b|\bomt\b|bob finance|\bwish money\b", "{m} payment methods wallet"),
    (r"ka(?:r|rt)e? bancaire|carte|\bvisa\b|mastercard", "card payment"),
    (r"\bkesh\b|\bcash\b|espèces|كاش", "cash payment"),
    (r"paiement|payer|bedfa3|kif bedfa3|الدفع|طريقة الدفع", "payment methods"),
    # Commerce
    (r"2adde|addeh|\badde\b|addech|adesh|\bb ?kam\b|\bbi ?kam\b|combien|\bprix\b|\bسعر\b|كم سعر|\bas3ar\b", "price"),
    (r"offre de prix|\bdevis\b|عرض سعر", "quotation"),
    (r"fi menno|fi mennon|fi menna|mawjoud[eiy]?|\bdispo(?:nible)?s?\b|en stock|متوفر|موجود", "in stock availability"),
    (r"5assem|khassem|\bremise\b|réduction|prix revendeur|revendeur|سعر جملة|\bjomle\b|\bjemle\b", "discount wholesale"),
    (r"tarkib|tarkeeb|installation|installer|تركيب", "installation"),
    (r"mwefe2|mwafe2|muwafe2|je confirme|confirmé|اعتمد الطلب|اعتمد", "accept confirm"),
    (r"ayne sar l order|ayn sar l order|wen sar l order|wayn sar l order|où est ma commande|ma commande|وين طلبيتي|طلبيتي", "order status"),
    (r"jehez|jehiz|jehze|prête?s? [àa] récupérer|prête?s?|جاهز", "ready"),
    (r"bat3el|bta3el|\blghi\b|\bilghi\b|annuler|annulez|annulation|ألغي|الغي|إلغاء", "cancel"),
    # Hardware
    (r"ondulateur|انفرتر|inverter|\bkahraba\b", "ups inverter power"),
    (r"ba6ariya|ba6ariyye|batterie|بطارية", "battery"),
    (r"kamera|kameret|caméras?|cameras?|كاميرات|كاميرا", "camera"),
    (r"tesjil|enregistreur|جهاز تسجيل", "nvr dvr recorder"),
    (r"routeur", "router"),
    (r"\bkabl\b|câble|كابل", "cable"),
    (r"6ab3a|imprimante|طابعة", "printer"),
    (r"7eber|cartouche|حبر", "ink toner"),
    (r"shashe|écran|شاشة", "screen monitor"),
    (r"ordinateur portable|\bportable\b|\blaptop\b|لابتوب", "laptop"),
    # Faults / support
    (r"3atlan|3otol|kharben|5arben|ma bi dawi|ma 3am ydawi|ma 3am yeshte8el|ne s'allume plus|ne d[ée]marre plus|en panne|طافي|معطل|خربان", "broken not powering on fault"),
    (r"bi ?6affi|bye7ma|surchauffe|بيعمل ريستارت", "overheating shutdown"),
    (r"bi zammer|bi zammir|bizammer|bip continu|بيزمر", "continuous beep alarm"),
    (r"daw a7mar|ضو أحمر|voyant rouge", "red led"),
    (r"kafale|kafele|garantie|ضمان|كفالة", "warranty"),
    (r"9eyene|siyene|tasli7|réparation|réparer|تصليح", "repair"),
    # Intent prefixes / urgency
    (r"\bbaddi\b|\bbadde\b|\bbade\b|\bbadna\b|je veux|je voudrais|بدي|محتاج", "i want"),
    (r"3ajil|\bsari3\b|halla2|\blyom\b|\bl ?yom\b|ضروري|اليوم", "urgent"),
]
_PHRASE_RES = [(re.compile(p, re.IGNORECASE), en) for p, en in _PHRASES]

# Arabizi / French filler words dropped from the English query.
_PII_TOKEN_RE = re.compile(r"\b(?:CLIENT|NAME|PHONE|EMAIL)_\d+\b")

_FILLER = {
    "esmi", "ismi", "lal", "lel", "kil", "shway", "zalame", "ma", "3ande", "3andi", "3anna", "bel", "bi", "zabt",
    "l", "el", "il", "3al", "3a", "ma3", "w", "wa", "ya", "please", "plz", "pls", "svp", "merci", "ktir",
    "le", "la", "les", "de", "des", "du", "un", "une", "et", "pour", "est", "ce", "que", "qui", "vous",
    "je", "nous", "on", "a", "à", "au", "aux", "en", "ana", "enta", "inta", "fi", "iza", "eza", "shi",
    "kamen", "hello", "hi", "bonjour", "marhaba", "salut", "salam", "kifak", "kifik", "habibi", "khayye",
}

FAQ_TOPICS: dict[str, tuple[str, ...]] = {
    "opening_hours": ("opening hours", "hours", "open", "close", "saturday", "sunday", "holiday"),
    "branches": ("branch", "address", "location", "showroom", "where are you", "parking"),
    "contact": ("phone", "hotline", "whatsapp number", "email address", "contact"),
    "payment_methods": ("payment", "pay", "wallet", "cash", "card", "transfer", "bank", "lbp", "dollar"),
    "delivery_zones": ("delivery", "deliver", "shipping", "ship", "zone", "aramex", "courier"),
    "returns_policy": ("return", "refund", "exchange", "doa"),
    "vat_invoices": ("invoice", "vat", "fiscal"),
}


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def normalize_to_english(text: str) -> str:
    """Translate known Arabizi/FR/AR phrases into English search tokens; keep model codes."""
    out = _PII_TOKEN_RE.sub(" ", text).lower()
    for pattern, english in _PHRASE_RES:
        out = pattern.sub(lambda m, e=english: " " + e.replace("{m}", m.group(0)) + " ", out)
    tokens = re.findall(r"[a-z0-9][a-z0-9\-/.+]*", strip_accents(out))
    kept: list[str] = []
    for tok in tokens:
        tok = tok.strip(".-/")
        if tok and tok not in _FILLER and tok not in kept:
            kept.append(tok)
    return " ".join(kept)


def detect_faq_topic(normalized_en: str) -> Optional[str]:
    best, best_hits = None, 0
    for topic, keys in FAQ_TOPICS.items():
        hits = sum(1 for k in keys if re.search(rf"\b{re.escape(k)}", normalized_en))
        if hits > best_hits:
            best, best_hits = topic, hits
    return best


# --------------------------------------------------------------------------
# Language detection
# --------------------------------------------------------------------------
_ARABIC_CHAR = re.compile(r"[؀-ۿ]")
_ARABIZI_DIGIT_WORD = re.compile(r"\b[a-z]*[a-z][2356789][a-z]*\b|\b[2356789][a-z]{2,}\b", re.IGNORECASE)
_ARABIZI_WORDS = {
    "baddi", "badde", "bade", "badna", "shu", "chou", "kif", "kifak", "kifik", "fi", "w", "ya", "mish", "msh",
    "ma", "iza", "eza", "kamen", "tamem", "ktir", "menno", "wayn", "wen", "ayya", "ana", "esmi", "halla2",
    "lyom", "bokra", "hek", "hayda", "hayde", "zalame", "khayye", "habibi", "mnih", "mni7", "tayeb", "ok3",
    "le2", "eh", "akid", "yalla", "sar", "rad", "jeye", "bas", "kil", "shway", "lamma", "ba3den", "ken",
    "ma3", "3al", "3a", "mwefe2", "2adde", "kharben", "3ajil", "7ada",
}
_FRENCH_WORDS = {
    "bonjour", "bonsoir", "je", "vous", "nous", "est-ce", "est", "pour", "avec", "svp", "pas", "une", "des",
    "les", "mon", "ma", "mes", "votre", "vos", "commande", "devis", "combien", "prix", "merci", "monsieur",
    "madame", "société", "societe", "c'est", "ça", "voulez", "veux", "voudrais", "acheter", "livraison",
    "dans", "sur", "aussi", "très", "tres", "bien", "pressé", "presse", "facture", "délivrez",
    "quels", "quel", "quelle", "quelles", "horaires", "samedi", "dimanche", "ouvert", "ouverte", "fermé", "fermez",
    "imprimante", "fait", "sont", "êtes", "avez", "pouvez", "mais", "ordinateur", "écran", "panne",
}


def _is_arabizi_digit_word(word: str) -> bool:
    """'ma3', '7ada', 'se3a', '2adde' - but not model codes like 'l3250', 'i5', 'g16', 'x1504va'."""
    digits = re.findall(r"\d", word)
    letters = re.findall(r"[a-z]", word)
    return len(digits) == 1 and digits[0] in "2356789" and len(letters) >= 2 and len(word) >= 3


def detect_language(text: str) -> Language:
    letters = [c for c in text if c.isalpha()]
    arabic = sum(1 for c in letters if _ARABIC_CHAR.match(c))
    arabic_words = len(re.findall(r"[؀-ۿ]{2,}", text))
    if letters and (arabic / len(letters) >= 0.3 or arabic_words >= 2):
        return Language.AR
    low = text.lower()
    words = re.findall(r"[a-zàâçéèêëîïôûùüÿœ0-9'\-]+", low)
    arabizi = sum(1 for w in re.findall(r"[a-z0-9]+", low) if _is_arabizi_digit_word(w)) \
        + sum(1 for w in words if w in _ARABIZI_WORDS)
    french = sum(1 for w in words if w in _FRENCH_WORDS or w.startswith(("l'", "d'", "qu'"))) \
        + (2 if re.search(r"[éèêàçùûîôâëï]", low) else 0)
    if arabizi >= 2 and arabizi >= french:
        return Language.ARABIZI
    if french >= 2:
        return Language.FR
    if arabizi >= 1 and french == 0:
        return Language.ARABIZI
    return Language.EN


# --------------------------------------------------------------------------
# Human-request / abuse / threat detectors (glossary sections 4-5)
# --------------------------------------------------------------------------
_HUMAN_REQUEST = re.compile(
    r"(?ix)"
    r"\bba?dd?[ie]\s+(?:e?h?ke|e?7ke|i7ki|e7ki|ehki|its?el)\s+(?:ma3|m3)\s+(?:7ada|7ad|shi\s*7ada|insen|moudir|mudir|l?\s*moudir|ensen)"
    r"|\b7awel(?:ne|ni|na)\b|\bwasselne\s+(?:3a|ma3)\b"
    r"|\bma\s+ba?dd?[ie]\s+(?:robot|ai|bot|aleh|ale)\b"
    r"|\bkhall?i\s+7ada\s+(?:yde22ele|ydi2ele|ye7kine|ye7kini|ytasel)\b"
    r"|\b(?:speak|talk|chat)\s+(?:to|with)\s+(?:a\s+|an\s+|some\s*one\s*|the\s+)?(?:human|person|agent|someone|somebody|manager|representative|staff|employee|real\s+person)\b"
    r"|\breal\s+(?:person|human)\b|\bhuman\s+(?:please|agent|being)\b|\bget\s+me\s+(?:a\s+|the\s+)?(?:manager|human|supervisor)\b"
    r"|\btransfer\s+(?:me\s+)?to\s+(?:an?\s+)?(?:agent|human|person|operator)\b|\bno\s+(?:more\s+)?(?:bots?|robots?|ai)\b"
    r"|\bparler\s+(?:à|a|avec)\s+(?:un|une|quelqu'un|le|la)\s*(?:humain|personne|responsable|conseiller|agent|manager|directeur)?"
    r"|\bpassez[- ]moi\s+(?:un|le|la)\s+(?:responsable|directeur|manager|conseiller)\b|\barr[êe]te[zr]?\s+(?:le|ce)\s+(?:bot|robot)\b"
    r"|بدي\s*احكي\s*مع\s*حدا|بدي\s*إحكي\s*مع\s*حدا|حولني|بدي\s*المدير|ما\s*بدي\s*رد\s*آلي|ما\s*بدي\s*روبوت"
)
_FALSE_POSITIVES = re.compile(
    r"(?i)master\s*/\s*slave|slave\s+(?:inverter|unit|mode)|(?:female|male)\s*/?\s*(?:male|female)?\s+(?:bnc|connector|plug|rj45)"
    r"|kill\s+(?:the\s+)?process|dead\s+(?:server|pixel|unit|battery)|black\s*list(?:ed)?\s+serial|blacklisted"
)
_ABUSE = re.compile(
    r"(?ix)"
    # Lebanese / pan-Arabic (Arabizi + script)
    r"\bkess?\s*(?:ekht|ommak|emmak|okhtak|ekhtak|ummak)\w*|\bkes\s+\w+|\bayr(?:e|i)?\s+(?:fik|bi|b)\w*|\bsharmou?t\w*|\bmanyou?k\w*"
    r"|\b3ars\w*|\bkol\s+khara\b|\bkhara\s+(?:3a|3la|3layk|fik|bi)\w*|\byel3an\w*|\btfou\b|\bwlad\s+l\s*\w+|\bibn\s+l\s*\w+"
    r"|\bnassabin\b|\bnasabin\b|\b7aramiyy?e\b|\b7aramiye\b|\bhar?amiyye\b|\bzbele\b"
    r"|كس\s*\S+|شرموط\S*|منيوك\S*|نصابين|حرامية|يلعن\S*|ابن\s+ال\S+|ولاد\s+ال\S+|كول\s+خرا"
    # French
    r"|\bconnards?\b|\bencul[ée]s?\b|\bmerde\s+de\s+service\b|\bvoleurs\b|\bescrocs\b|\bferme\s+ta\s+gueule\b|\bnique\w*"
    # English / global
    r"|\bf+u+c+k+\w*|\bf\*+ck\w*|\bbitch\w*|\bb\*+tch\w*|\bscammers?\b|\bfrauds?ters?\b|\byou\s+frauds?\b|\bfrauds\b"
    r"|\bpiece\s+of\s+sh(?:i|\*)t\b|\bassholes?\b|\bmotherf\w*|\bcunt\w*"
    r"|\bputa\b|\bmierda\b|\bestafadores\b"
)
_THREAT = re.compile(
    r"(?ix)"
    r"7emeyet\s+l\s*mostahlek|7imayet\s+el\s*mostahlek|7emaye\s+l\s*mostahlek|consumer\s+protection|حماية\s+المستهلك"
    r"|\b(?:i(?:'ll|\s+will)\s+)?(?:sue|suing)\s+(?:you|gcs|the\s+company)\b|\blawyer\b|\bavocat\b|\bmo7ame\b|\bma7kame\b"
    r"|\bpolice\b|\bplainte\b|\bdarak\b|\bshakwa\b|\beshtke\b|\bechtke\b|\bra7\s+eshtke\b"
    r"|\b(?:i(?:'ll|\s+will)\s+)?(?:kill|hurt|beat)\s+(?:you|u|him|them)\b|\bra7\s+(?:2otlak|e2tlak|ekser|kasser)\w*"
    r"|\b(?:post|expose)\s+(?:you|this|it)\s+(?:on|everywhere)|\bfaddi7a\b|\bscandal\b|\bviral\b"
    r"|\bjeye\s+3al\s+ma7al\b.*\b(?:ekser|kasser|shoufkon|bwarjikon)\b"
)
_ANGER_MARKERS = re.compile(
    r"(?ix)ma\s*7ada\s*rad|no\s*one\s*(?:replied|answered|responds?)|nobody\s+(?:replied|answers?)|still\s+waiting"
    r"|[0-9]+\s*(?:iyyem|iyem|days|jours)\b|unacceptable|inacceptable|ridiculous|worst|terrible|disgusting|honte"
    r"|za3lan|za3lane|ma32oul|mish\s+ma32oul|\bputain\b|\bshit\b|\bwtf\b|\bdamn\b|!!!|\?\?\?|عيب|مش\s+معقول"
)
_POSITIVE_MARKERS = re.compile(r"(?i)merci|thanks?|thank you|tamem|mamnoun|shukran|great|perfect|parfait|super|🙏|❤|👍|شكرا")


@dataclass
class SafetySignals:
    human_request: bool = False
    abusive: bool = False
    threat: bool = False
    anger_score: float = 0.0
    sentiment_score: float = 0.0
    labels: list[str] = field(default_factory=list)


def safety_signals(text: str) -> SafetySignals:
    """Deterministic human-request / abuse / threat / anger detection."""
    clean = _FALSE_POSITIVES.sub(" ", text)
    s = SafetySignals()
    if _HUMAN_REQUEST.search(clean):
        s.human_request, s.labels = True, s.labels + ["human_request"]
    m = _ABUSE.search(clean)
    if m:
        s.abusive, s.labels = True, s.labels + [f"abuse:{m.group(0).strip()[:20]}"]
    if _THREAT.search(clean):
        s.threat, s.labels = True, s.labels + ["threat"]
    anger = 0.25 * len(_ANGER_MARKERS.findall(clean))
    caps = re.findall(r"\b[A-Z]{4,}\b", text)
    anger += 0.15 * min(len(caps), 3)
    # Frustration alone stays below the single-message lock threshold (0.85); sustained
    # frustration locks via handoff_rules.lock_triggers.frustration_streak instead.
    anger = min(anger, 0.8)
    if s.abusive:
        anger = max(anger, 0.95)
    if s.threat:
        anger = max(anger, 0.9)
    s.anger_score = round(min(anger, 1.0), 2)
    positive = 0.3 * len(_POSITIVE_MARKERS.findall(text))
    s.sentiment_score = round(max(-1.0, min(1.0, positive - s.anger_score)), 2)
    return s


# --------------------------------------------------------------------------
# Entity extraction
# --------------------------------------------------------------------------
QUOTE_ID_RE = re.compile(r"\bQ-\d{3,}(?:-\d{3,})?\b", re.IGNORECASE)
ORDER_ID_RE = re.compile(r"\bSO-\d{4}-\d{3,}\b", re.IGNORECASE)
TICKET_ID_RE = re.compile(r"\bT-\d{4}-\d{3,}\b", re.IGNORECASE)
SERIAL_RE = re.compile(
    r"(?i)(?:\bs\s*/\s*n|\bserial(?:\s+(?:number|no\.?|#))?|\bnum[ée]ro\s+de\s+s[ée]rie|\bn[°o]\s*de\s*s[ée]rie|\braqam\s+l?\s*serial|الرقم التسلسلي)"
    r"\s*(?:is|:|#|=|-)?\s*([A-Z0-9][A-Z0-9\-]{5,24})"
)
_BARE_SERIAL_RE = re.compile(r"^\s*([A-Z0-9][A-Z0-9\-]{5,24})\s*$", re.IGNORECASE)
_PRICE_CLAIM_RE = re.compile(r"(?i)(?:\$\s?(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s?(?:\$|usd\b|dollars?\b))")
_QTY_RE = re.compile(
    r"(?i)(?:\bqty\s*[:=]?\s*|\bquantit[yé]\s*[:=]?\s*|\bx\s?)(\d{1,5})\b"
    r"|\b(\d{1,5})\s*(?:x\b|pcs?\b|pieces?\b|pi[eè]ces?\b|units?\b|unit[ée]s?\b|7abbe\b|wa7de\b|boxes\b|rolls?\b|qty\b"
    r"|laptops?\b|cameras?\b|cam[ée]ras?\b|printers?\b|ups\b|servers?\b|kits?\b|routers?\b|switch(?:es)?\b|screens?\b|monitors?\b"
    r"|batteries\b|panels?\b|ordinateurs?\b|imprimantes?\b|kameret\b|kamerat\b"
    # "2 Asus Vivobook", "1 Dell PowerEdge": a count directly followed by a brand
    r"|asus\b|hp\b|dell\b|lenovo\b|hpe\b|hikvision\b|apc\b|epson\b|canon\b|tp-?link\b|mikrotik\b|ubiquiti\b"
    r"|unifi\b|cisco\b|samsung\b|growatt\b|jinko\b)"
)
_WORD_NUMBERS = {
    "one": 1, "a single": 1, "wa7de": 1, "wa7ad": 1, "une": 1, "un seul": 1, "two": 2, "tnen": 2, "tenen": 2,
    "deux": 2, "three": 3, "tlete": 3, "trois": 3, "four": 4, "arb3a": 4, "quatre": 4, "five": 5, "khamse": 5,
    "cinq": 5, "ten": 10, "3ashra": 10, "dix": 10,
}
_URGENT_RE = re.compile(r"(?i)3ajil|\bsari3\b|halla2|\blyom\b|\bl ?yom\b|\btoday\b|\basap\b|\burgent\b|\bnow\b|aujourd'hui|tout de suite|ضروري|اليوم|عاجل|right away|immediately")
_NORMAL_RE = re.compile(r"(?i)mish\s*(?:mesta3jil|msta3jil|3ajil|مستعجل)|3a\s*mahlak|3a\s*ma[h7]lak|pas\s+press[ée]|no\s+rush|not\s+urgent|this\s+week|next\s+week|semaine\s+prochaine|dans\s+\d+\s+semaines|in\s+\d+\s+weeks|ما\s*في\s*عجلة|pas\s+urgent"
    # a stated deadline is a timeline, not "now": "before Friday", "by Monday", "avant vendredi", "2abl l jom3a"
    r"|\b(?:before|by|until|no\s+later\s+than)\s+(?:next\s+|this\s+)?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|end\s+of\s+(?:the\s+)?(?:week|month))\b"
    r"|\b(?:avant|d'ici)\s+(?:lundi|mardi|mercredi|jeudi|vendredi|samedi|la\s+fin\s+du\s+mois)\b"
    r"|\b(?:2abl|abl|9abl)\s+(?:l\s*|el\s*)?(?:jom3a|joma3|sabt|sabet|ahad|tnen|tlete|arb3a|khamis|e5er\s+l\s*shahr)\b")
_DISCOUNT_RE = re.compile(r"(?i)discount|wholesale|reseller|bulk\s+price|price\s+match|remise|r[ée]duction|revendeur|prix\s+de\s+gros|5assem|khassem|jomle|jemle|سعر\s+جملة|installer\s+price|tender\s+price")
_INSTALL_RE = re.compile(r"(?i)install(?:ation|er|ed)?|site\s+survey|cabling\s+labou?r|c[âa]blage|tarkib|tarkeeb|تركيب|commissioning|mounting")
_PROFORMA_RE = re.compile(r"(?i)proforma|pro-forma|tender|appel d'offres?|credit\s+terms?|on\s+credit|deferred\s+(?:payment|check)|ngo|donor|bank\s+compliance|embassy")


def extract_quantity(text: str) -> Optional[int]:
    m = _QTY_RE.search(text)
    if m:
        value = int(m.group(1) or m.group(2))
        return value if 1 <= value <= 100_000 else None
    low = text.lower()
    for word, value in _WORD_NUMBERS.items():
        if re.search(rf"\b{re.escape(word)}\b\s+(?:pcs?|pieces?|units?|laptops?|cameras?|printers?|ups|7abbe)", low):
            return value
    return None


def extract_bare_number(text: str) -> Optional[int]:
    """A reply that is just a number ("2", "2 please") - used when a quantity was asked."""
    m = re.fullmatch(r"\s*(\d{1,5})\s*(?:please|plz|svp|merci|pcs?|bas|only|faqat)?\s*[.!]?\s*", text, re.IGNORECASE)
    return int(m.group(1)) if m and int(m.group(1)) >= 1 else None


def extract_urgency(text: str) -> Optional[Urgency]:
    if _NORMAL_RE.search(text):
        return Urgency.NORMAL
    if _URGENT_RE.search(text):
        return Urgency.URGENT
    return None


def extract_serial(text: str, allow_bare: bool = False) -> Optional[str]:
    m = SERIAL_RE.search(text)
    if m and re.search(r"\d", m.group(1)):
        return m.group(1).upper()
    if allow_bare:
        b = _BARE_SERIAL_RE.match(text)
        if b and re.search(r"\d", b.group(1)) and re.search(r"[A-Za-z]", b.group(1)):
            return b.group(1).upper()
    return None


def extract_price_claim(text: str) -> Optional[float]:
    m = _PRICE_CLAIM_RE.search(text)
    if not m:
        return None
    try:
        return float((m.group(1) or m.group(2)).replace(",", ""))
    except ValueError:
        return None


def extract_entities(text: str, normalized_en: str = "") -> Entities:
    normalized_en = normalized_en or normalize_to_english(text)
    quote = QUOTE_ID_RE.search(text)
    order = ORDER_ID_RE.search(text)
    ticket = TICKET_ID_RE.search(text)
    product_query = _product_query(normalized_en)
    return Entities(
        product_query=product_query,
        quantity=extract_quantity(text),
        urgency=extract_urgency(text),
        quote_id=quote.group(0).upper() if quote else None,
        order_id=order.group(0).upper() if order else None,
        ticket_id=ticket.group(0).upper() if ticket else None,
        serial_number=extract_serial(text),
        model=product_query,
        symptoms=_symptoms(normalized_en),
        claimed_unit_price_usd=extract_price_claim(text),
        wants_discount=bool(_DISCOUNT_RE.search(text)),
        wants_installation=bool(_INSTALL_RE.search(text)),
        wants_proforma_or_credit=bool(_PROFORMA_RE.search(text)),
    )


_NON_PRODUCT = {
    "price", "quotation", "i", "want", "urgent", "in", "stock", "availability", "accept", "confirm", "order", "status",
    "how", "much", "is", "the", "for", "do", "you", "have", "can", "get", "me", "need", "we", "a", "an", "of", "and",
    "what", "please", "cost", "costs", "quote", "available", "today", "now", "pickup", "delivery", "ready", "my",
    "your", "with", "to", "on", "it", "this", "that", "there", "any", "qty", "quantity", "units", "pcs", "pieces",
    "discount", "wholesale", "installation", "would", "like", "buy", "send", "give", "hi", "hello", "thanks", "thank",
}


def _product_query(normalized_en: str) -> Optional[str]:
    tokens = [t for t in normalized_en.split()
              if t not in _NON_PRODUCT and len(t) > 1 and not re.fullmatch(r"q-\d+.*|so-\d.*|t-\d{4}.*", t)]
    return " ".join(tokens) if tokens else None


_SYMPTOM_KEYS = (
    "broken", "not powering on", "fault", "overheating", "shutdown", "beep", "alarm", "red led", "screen", "flicker",
    "noise", "error", "not working", "doesn't work", "does not", "won't", "dead", "cracked", "no signal", "offline",
    "not detecting", "stopped", "slow", "restart", "boot",
)


def _symptoms(normalized_en: str) -> Optional[str]:
    return normalized_en if any(k in normalized_en for k in _SYMPTOM_KEYS) else None


# --------------------------------------------------------------------------
# Rule-based intent classification (mock LLM + sanity checks)
# --------------------------------------------------------------------------
_ACCEPT_RE = re.compile(r"(?i)mwefe2|mwafe2|muwafe2|\baccept(?:ed)?\b|\bconfirm(?:ed)?\b|go ahead|place the order|book it|je confirme|j'accepte|ok 3al devis|اعتمد|موافق|\bproceed\b")
_STATUS_RE = re.compile(r"(?i)where is my order|order status|status of (?:my )?order|\b(?:my|the|l) order\b|order ready|ayne? sar|wayn sar|wen sar|o[uù] est ma commande|ma commande|jehez|jehiz|ready for pick ?up|is it ready|prête?|وين طلبيتي|\bSO-\d")
_PURCHASE_RE = re.compile(r"(?i)\b(?:i|we)\s+(?:need|want|would like|'d like)\b|\bbuy\b|\bpurchase\b|\bbaddi\b|\bbadna\b|je veux|je voudrais|nous voulons|\bplease\b|\bsvp\b|بدي|بدنا")
_CANCEL_RE = re.compile(r"(?i)\bcancel|annul|bat3el|bta3el|\blghi\b|\bilghi\b|ألغي|الغي|إلغاء|ma ba(?:d|dd)i l order")
_SUPPORT_RE = re.compile(
    r"(?i)warranty|garantie|kafale|kafele|repair|r[ée]par|9eyene|siyene|tasli7|\brma\b|ticket|\bT-\d{4}|serial|s\s*/\s*n\b|"
    r"broken|not powering|power on|turn on|won't|doesn't work|not working|stopped working|kharben|5arben|3atlan|ma bi dawi|"
    r"ne s'allume|en panne|beep|bi zammer|red led|daw a7mar|overheat|flicker|cracked|dead|defect|faulty|fault|طافي|معطل|خربان|تصليح|كفالة|ضمان|"
    r"not detecting|no signal|replace (?:it|battery)|password reset|replace-battery|"
    r"\berror\b|paper jam|\bjam(?:med)?\b|not printing|keeps? restarting|restarts?\b|\bstuck\b|\bproblem\b|\bissue\b|"
    r"meshkle|mushkile|probl[eè]me|ne marche|ne fonctionne|ma 3am yemshi|bourrage|ne d[ée]marre|مشكلة"
)
_PRICE_RE = re.compile(r"(?i)\bprice\b|how much|\bcost\b|\bquot(?:e|ation)\b|\bdevis\b|proforma|tender|\boffer\b|2adde|addech|b ?kam|combien|\bprix\b|سعر|as3ar|discount|remise")
_STOCK_RE = re.compile(r"(?i)in stock|availability|available|do you have|fi menno|mawjoud|dispo|en stock|bel stock|b(?:el|l)\s*mekhzan|3[ae]nd(?:kon|kom|kn)\b|fi\s+3[ae]nd(?:kon|kom)|متوفر|موجود")
_GREETING_RE = re.compile(r"(?i)^\s*(?:hi|hello|hey|bonjour|bonsoir|salut|marhaba|mar7aba|kifak|kifik|salam|good (?:morning|evening)|مرحبا|السلام عليكم)\b[\s!.,]*(?:\w+[\s!.,]*){0,2}$")


def classify_intent(text: str, normalized_en: str, entities: Entities, signals: SafetySignals) -> Intent:
    if signals.human_request:
        return Intent.HUMAN_REQUEST
    if signals.abusive or signals.threat:
        return Intent.ABUSE
    blob = f"{text} \n {normalized_en}"
    if _CANCEL_RE.search(blob) and (entities.order_id or entities.quote_id or re.search(r"(?i)order|commande|طلب", blob)):
        return Intent.ORDER_CANCEL
    if entities.quote_id and _ACCEPT_RE.search(blob):
        return Intent.ORDER_ACCEPT
    if entities.order_id or _STATUS_RE.search(blob):
        return Intent.ORDER_STATUS
    if entities.quote_id:
        return Intent.ORDER_ACCEPT if not _PRICE_RE.search(blob) or _ACCEPT_RE.search(blob) else Intent.ORDER_STATUS
    if entities.ticket_id or entities.serial_number or _SUPPORT_RE.search(blob):
        return Intent.SUPPORT
    faq_topic = detect_faq_topic(normalized_en)
    if _PRICE_RE.search(blob) and not (faq_topic == "delivery_zones" and not entities.product_query):
        return Intent.PRICE_QUOTE
    if _STOCK_RE.search(blob):
        return Intent.STOCK_CHECK
    if entities.quantity and entities.product_query and not faq_topic:
        return Intent.PRICE_QUOTE  # "2 Epson EcoTank L3250 please" / "I need 30 Asus ..." = purchase request
    if _PURCHASE_RE.search(blob) and entities.product_query and not faq_topic \
            and re.search(r"\d", entities.product_query):
        return Intent.PRICE_QUOTE
    if faq_topic:
        return Intent.FAQ
    if _ACCEPT_RE.search(blob):
        return Intent.ORDER_ACCEPT
    if _GREETING_RE.search(text):
        return Intent.GREETING
    return Intent.OTHER
