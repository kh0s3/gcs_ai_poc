"""Deterministic parsers for internal staff email replies (Phase 4).

No LLM is involved: a staff reply is turned into a small, typed decision that the
wake-up handlers (``agents/wakeups.py``) apply to SQLite. Quoted history (``> ...``,
"On ... wrote:", "-----Original Message-----") is stripped first, so numbers from the
AI's own request (e.g. "max 336 h") can never be mistaken for the staff member's answer.

Accepted forms (free text or the Streamlit 1-click templates), EN/FR plus a little Arabizi:

* Pricing Manager:  "APPROVED unit price USD 1,450, valid 72h" · "price: 1450$ validity 3 days"
                    "total 4,350 USD" · "SKU: DELL-R250-E2314" (needed for kits) · "declined / cannot quote"
* Procurement:      "ETA 10 days" · "available in 2 weeks" · "lead time: 14 days"
* Stock / Sales:    "READY for pickup" · "not ready yet, new ETA 3 days" · "dispatched / shipped / out for delivery"
                    · "delivered"
* Technician:       "STATUS: IN_REPAIR" · "RMA APPROVED" · "fixed, ready for pickup" · "ETA 3 days"
                    "CLIENT: <text for the client>" · "INTERNAL: <staff-only note>" (never forwarded)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from core.models import TicketStatus

# --------------------------------------------------------------------------
# Cleaning
# --------------------------------------------------------------------------
_QUOTE_HEADER_RE = re.compile(r"(?im)^\s*(-{2,}\s*original message\s*-{2,}|on\b.{0,160}\bwrote:|de\s*:.*|from\s*:.*)\s*$")
# a sign-off line ON ITS OWN ("Best regards," / "Thanks!") and everything below it (signature block)
_SIGNOFF_RE = re.compile(r"(?ims)^\s*(best regards|regards|kind regards|thanks|thank you|merci|cordialement|cheers)"
                         r"[ \t,.!]*$.*\Z")


def strip_quoted(body: str) -> str:
    """Drop quoted history and the sign-off block; keep only what the staff member wrote."""
    m = _QUOTE_HEADER_RE.search(body or "")
    text = (body or "")[: m.start()] if m else (body or "")
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith(">")]
    text = "\n".join(lines)
    text = _SIGNOFF_RE.sub("", text)
    return text.strip()


def _num(raw: str) -> Optional[float]:
    raw = raw.replace(",", "").replace(" ", "")
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if 0 < value < 10_000_000 else None


_DAYS_RE = re.compile(r"(\d{1,3})\s*(h|hrs?|hours?|heures?|d|days?|jours?|iyyem|w|wks?|weeks?|semaines?)\b", re.I)


def _to_hours(n: int, unit: str) -> int:
    u = unit.lower()
    if u.startswith("h"):
        return n
    if u.startswith(("w", "s")):
        return n * 7 * 24
    return n * 24


def _to_days(n: int, unit: str) -> int:
    return max(1, round(_to_hours(n, unit) / 24))


# --------------------------------------------------------------------------
# Pricing Manager / Procurement
# --------------------------------------------------------------------------
_DECLINE_RE = re.compile(r"(?i)\b(declin\w*|reject\w*|refus\w*|not approved|cannot quote|can'?t quote|unable to quote|"
                         r"no quote|won'?t quote|ma fina)\b")
_UNIT_PRICE_RES = [
    re.compile(r"(?i)\bunit\s*price\b\s*[:=]?\s*(?:usd|us\$|\$)?\s*(\d[\d,]*(?:\.\d{1,2})?)\s*(?:usd|\$)?"),
    re.compile(r"(?i)\bprix\s*unitaire\b\s*[:=]?\s*(?:usd|\$)?\s*(\d[\d,]*(?:\.\d{1,2})?)"),
    re.compile(r"(?i)\b(?:price|prix|si3r)\b\s*(?:per\s*unit\s*)?[:=]?\s*(?:usd|us\$|\$)?\s*(\d[\d,]*(?:\.\d{1,2})?)"),
    re.compile(r"(?i)(?:usd|us\$|\$)\s*(\d[\d,]*(?:\.\d{1,2})?)\s*(?:/|per|each|l\s*wa7de|l'unit[eé]|par unit[eé])"),
    re.compile(r"(?i)(\d[\d,]*(?:\.\d{1,2})?)\s*(?:usd|\$)\s*(?:/|per|each|l\s*wa7de|l'unit[eé]|par unit[eé])"),
]
_TOTAL_RE = re.compile(r"(?i)\btotal\b\s*[:=]?\s*(?:usd|us\$|\$)?\s*(\d[\d,]*(?:\.\d{1,2})?)")
_BARE_PRICE_RE = re.compile(r"(?i)(?:usd|us\$|\$)\s*(\d[\d,]*(?:\.\d{1,2})?)|(\d[\d,]*(?:\.\d{1,2})?)\s*(?:usd|\$)")
_VALIDITY_RE = re.compile(r"(?i)\bvalid(?:ity|it[ée]|e)?(?![\w])(?:\s*(?:for|:|=|until|de))?\s*(\d{1,3})\s*(h|hrs?|hours?|d|days?|jours?|w|weeks?)\b")
_ETA_RE = re.compile(r"(?i)\b(?:eta|lead\s*time|d[ée]lai|available\s*in|arriv\w*\s*in|in\s*stock\s*in|back\s*in\s*stock\s*in|"
                     r"ready\s*in|ready\s*by|within)\b\s*[:=]?\s*(?:about|approx\.?|~)?\s*(\d{1,3})\s*"
                     r"(d|days?|jours?|w|wks?|weeks?|semaines?|iyyem|h|hours?)\b")
_SKU_RE = re.compile(r"(?i)\bsku\s*[:=#]?\s*([A-Z0-9][A-Z0-9\-_.]{2,59})")


@dataclass
class PricingDecision:
    declined: bool = False
    unit_price: Optional[float] = None
    total: Optional[float] = None
    validity_hours: Optional[int] = None
    eta_days: Optional[int] = None
    sku: Optional[str] = None
    text: str = ""

    @property
    def has_price(self) -> bool:
        return self.unit_price is not None or self.total is not None


def parse_pricing_reply(body: str) -> PricingDecision:
    text = strip_quoted(body)
    d = PricingDecision(text=text)
    d.declined = bool(_DECLINE_RE.search(text))
    for rx in _UNIT_PRICE_RES:
        m = rx.search(text)
        if m and (val := _num(m.group(1))) is not None:
            d.unit_price = val
            break
    if (m := _TOTAL_RE.search(text)) and (val := _num(m.group(1))) is not None:
        d.total = val
    if d.unit_price is None and d.total is None:
        prices = [v for m in _BARE_PRICE_RE.finditer(text) if (v := _num(m.group(1) or m.group(2))) is not None]
        if len(prices) == 1:  # one unambiguous amount = the unit price
            d.unit_price = prices[0]
    if m := _VALIDITY_RE.search(text):
        d.validity_hours = _to_hours(int(m.group(1)), m.group(2))
    if m := _ETA_RE.search(text):
        d.eta_days = _to_days(int(m.group(1)), m.group(2))
    if m := _SKU_RE.search(text):
        d.sku = m.group(1).upper()
    return d


# --------------------------------------------------------------------------
# Stock / Sales
# --------------------------------------------------------------------------
_NOT_READY_RE = re.compile(r"(?i)\b(not\s+(?:yet\s+)?ready|isn'?t\s+ready|not\s+prepared|pas\s+(?:encore\s+)?pr[eê]te?|"
                           r"ma\s+jehez|mesh\s+jehez|mish\s+jehez|delay\w*|backorder\w*|retard\w*|postpon\w*|new\s+eta)\b")
_READY_LATER_RE = re.compile(r"(?i)\bready\s+(?:in|by|within|on)\b")  # "ready in 3 days" = not ready yet
_READY_RE = re.compile(r"(?i)\b(ready|prepared|packed|pr[eê]te?|jehez|jehze)\b")
_DISPATCHED_RE = re.compile(r"(?i)\b(dispatch\w*|shipped|out\s+for\s+delivery|on\s+its\s+way|handed\s+(?:over\s+)?to\s+aramex|"
                            r"exp[ée]di[ée]e?|en\s+route)\b")
_DELIVERED_RE = re.compile(r"(?i)\b(delivered|livr[ée]e?|wosel|picked\s+up\s+by\s+(?:the\s+)?client|collected)\b")


@dataclass
class StockDecision:
    event: str  # ready | dispatched | delivered | delayed | note
    eta_days: Optional[int] = None
    text: str = ""


def parse_stock_reply(body: str) -> StockDecision:
    text = strip_quoted(body)
    eta = None
    if m := _ETA_RE.search(text):
        eta = _to_days(int(m.group(1)), m.group(2))
    if _DELIVERED_RE.search(text):
        return StockDecision("delivered", eta, text)
    if _DISPATCHED_RE.search(text):
        return StockDecision("dispatched", eta, text)
    if _NOT_READY_RE.search(text) or _READY_LATER_RE.search(text):
        return StockDecision("delayed", eta, text)
    if _READY_RE.search(text):
        return StockDecision("ready", eta, text)
    return StockDecision("delayed" if eta else "note", eta, text)


# --------------------------------------------------------------------------
# Technician
# --------------------------------------------------------------------------
_STATUS_TAG_RE = re.compile(r"(?im)^\s*status\s*[:=]\s*([a-z_ ]+?)\s*$")
_RMA_DENIED_RE = re.compile(r"(?i)\b(rma|replacement)\b[^.\n]{0,30}\b(denied|rejected|refused|not\s+approved|declined)\b|"
                            r"\b(denied|rejected|refused|not\s+approved|declined)\b[^.\n]{0,30}\b(rma|replacement)\b")
_RMA_APPROVED_RE = re.compile(r"(?i)\b(rma|replacement|swap)\b[^.\n]{0,30}\b(approved|authori[sz]ed|accepted|granted)\b|"
                              r"\b(approved|authori[sz]ed)\b[^.\n]{0,30}\b(rma|replacement)\b")
_RESOLVED_RE = re.compile(r"(?i)\b(fixed|repaired|resolved|ready\s+for\s+(?:pickup|collection)|r[ée]par[ée]e?|"
                          r"t9alla7|tsalla7|ready\s+to\s+collect)\b")
_INTERNAL_LINE_RE = re.compile(r"(?i)^\s*(internal|internal\s+note|note\s+to\s+staff|staff\s+only|interne|\[internal\])\s*[:\-\]]")
_INTERNAL_BLOCK_RE = re.compile(r"(?im)^\s*(-{2,}\s*internal\s*-{2,}|internal\s+notes?\s*:?\s*$|\[internal\]\s*$).*\Z",
                                re.DOTALL)
_CLIENT_LINE_RE = re.compile(r"(?i)^\s*(client|customer|to\s+client|for\s+client|message\s+to\s+client)\s*:\s*(.*)$")
_TAG_LINE_RE = re.compile(r"(?i)^\s*(status|rma|eta|diagnosis|diagnostic)\s*[:=]")
# confidential commercial info that must never reach a client even if a tech writes it
_CONFIDENTIAL_RE = re.compile(r"(?i)\b(supplier|dealer|wholesale|cost\s+price|our\s+cost|margin|distributor\s+price)\b")
_STAFF_EMAIL_RE = re.compile(r"[\w.+-]+@gcs-poc\.example\b", re.I)


@dataclass
class TechDecision:
    status: TicketStatus
    rma_authorized: bool
    eta_days: Optional[int]
    diagnosis: Optional[str]
    client_text: str            # safe, client-facing (internal notes stripped)
    stripped_internal: bool = False
    raw_text: str = field(default="", repr=False)

    @property
    def final(self) -> bool:
        return self.status in (TicketStatus.RESOLVED, TicketStatus.CLOSED, TicketStatus.RMA_APPROVED)


def client_safe_text(text: str) -> tuple[str, bool]:
    """Remove staff-only content from a technician reply. Returns (client_text, anything_stripped)."""
    stripped = False
    block = _INTERNAL_BLOCK_RE.search(text)
    if block:
        text, stripped = text[: block.start()], True
    client_lines: list[str] = []
    other: list[str] = []
    collecting_client = False
    for line in text.splitlines():
        if _INTERNAL_LINE_RE.match(line) or _CONFIDENTIAL_RE.search(line):
            stripped, collecting_client = True, False
            continue
        m = _CLIENT_LINE_RE.match(line)
        if m:
            collecting_client = True
            if m.group(2).strip():
                client_lines.append(m.group(2).strip())
            continue
        if _TAG_LINE_RE.match(line):
            collecting_client = False
            if line.split(":", 1)[0].strip().lower() in ("diagnosis", "diagnostic"):
                other.append(line.split(":", 1)[1].strip())
            continue
        if collecting_client:
            if line.strip():
                client_lines.append(line.strip())
            continue
        if line.strip():
            other.append(line.strip())
    chosen = client_lines if client_lines else other  # an explicit CLIENT: section wins
    if client_lines and other:
        stripped = True  # free-text staff remarks outside the CLIENT: section are not forwarded
    out = " ".join(chosen)
    out = _STAFF_EMAIL_RE.sub("our team", out)
    return " ".join(out.split())[:500], stripped


def parse_tech_reply(body: str) -> TechDecision:
    text = strip_quoted(body)
    status: Optional[TicketStatus] = None
    if m := _STATUS_TAG_RE.search(text):
        key = m.group(1).strip().upper().replace(" ", "_")
        status = TicketStatus.__members__.get(key)
    visible = _INTERNAL_BLOCK_RE.sub("", text)
    visible = "\n".join(ln for ln in visible.splitlines() if not _INTERNAL_LINE_RE.match(ln))
    rma = bool(_RMA_APPROVED_RE.search(visible)) and not _RMA_DENIED_RE.search(visible)
    if status is None:
        if rma:
            status = TicketStatus.RMA_APPROVED
        elif _RESOLVED_RE.search(visible):
            status = TicketStatus.RESOLVED
        else:
            status = TicketStatus.IN_REPAIR
    if status is TicketStatus.RMA_APPROVED:
        rma = True
    eta = None
    if m := _ETA_RE.search(visible):
        eta = _to_days(int(m.group(1)), m.group(2))
    diag = None
    if m := re.search(r"(?im)^\s*(?:diagnosis|diagnostic)\s*[:=]\s*(.+)$", visible):
        diag = m.group(1).strip()[:300]
    client_text, stripped = client_safe_text(text)
    return TechDecision(status=status, rma_authorized=rma, eta_days=eta, diagnosis=diag, client_text=client_text,
                        stripped_internal=stripped, raw_text=text)
