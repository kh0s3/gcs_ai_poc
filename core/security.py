"""Security layer that runs BEFORE any text reaches an LLM.

1. **PII masking vault** - Lebanese ``+961`` phones, emails and client names are
   replaced by deterministic salted SHA-256 tokens (``PHONE_4821``,
   ``EMAIL_0193``, ``NAME_7730``; sender identity -> ``CLIENT_8841``) and the
   mapping is stored in the ``pii_vault`` table. Only ``cs_lead`` /
   ``management`` roles may unmask.
2. **Prompt-injection firewall** - rule-based detector (EN / FR / Arabizi) that
   neutralizes instruction-override, role-hijack, prompt-leak, price/state
   tampering and SQL payloads, plus a helper to fence untrusted text.
3. **Rate limiter** - per-client sliding window (Denial-of-Wallet defense).
4. **Record signing** - HMAC signatures for quotes (Course anti-fraud check).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import threading
import time
import unicodedata
import warnings
from collections import defaultdict, deque
from typing import Any, Callable, Iterable, Optional

from pydantic import BaseModel, Field
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from core.models import PiiType, PiiVault
from core.settings import PLACEHOLDER_SALT_PREFIX, get_env, get_int

# =========================================================================== #
# Secrets
# =========================================================================== #
_DEV_SALT = "gcs-poc-dev-salt-not-for-production"


def _pii_salt() -> bytes:
    salt = get_env("PII_HASH_SALT", _DEV_SALT)
    if salt.startswith(PLACEHOLDER_SALT_PREFIX):
        warnings.warn(
            "PII_HASH_SALT is still the .env.example placeholder - set a long random value.",
            stacklevel=3,
        )
    return salt.encode("utf-8")


def _signing_key() -> bytes:
    key = get_env("QUOTE_SIGNING_KEY") or get_env("PII_HASH_SALT", _DEV_SALT)
    return ("quote-signing:" + key).encode("utf-8")


# =========================================================================== #
# 1. PII normalization + hashing
# =========================================================================== #
LB_LONG_PREFIXES = ("70", "71", "76", "78", "79", "81")  # 8-digit national numbers


def normalize_phone(raw: str) -> Optional[str]:
    """Return a Lebanese number in E.164 (``+9613123456``) or ``None``."""
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("00961"):
        digits = digits[5:]
    elif digits.startswith("961") and len(digits) >= 10:
        digits = digits[3:]
    if digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 8 and digits[:2] in LB_LONG_PREFIXES:
        return "+961" + digits
    if len(digits) == 7 and digits[0] in "1345679":
        return "+961" + digits
    return None


def normalize_email(raw: str) -> str:
    return raw.strip().lower()


def normalize_name(raw: str) -> str:
    return " ".join(raw.split()).casefold()


def _normalize(value: str, pii_type: PiiType) -> str:
    if pii_type in (PiiType.PHONE, PiiType.CLIENT):
        phone = normalize_phone(value)
        if phone:
            return phone
        if "@" in value:
            return normalize_email(value)
        return value.strip()
    if pii_type == PiiType.EMAIL:
        return normalize_email(value)
    return normalize_name(value)


def pii_digest(value: str, pii_type: PiiType) -> str:
    """Salted SHA-256 (HMAC) of the normalized value, namespaced by type."""
    message = f"{pii_type.value}:{_normalize(value, pii_type)}".encode("utf-8")
    return hmac.new(_pii_salt(), message, hashlib.sha256).hexdigest()


class PIIVault:
    """Deterministic tokenization backed by the ``pii_vault`` table."""

    AUTHORIZED_UNMASK_ROLES = frozenset({"cs_lead", "management"})
    _TOKEN_DIGITS = (4, 6, 8, 12)  # grow only on (rare) collisions

    def __init__(self, engine: Engine):
        self.engine = engine
        self._lock = threading.Lock()

    def tokenize(self, value: str, pii_type: PiiType) -> str:
        digest = pii_digest(value, pii_type)
        with self._lock, Session(self.engine) as session:
            existing = session.exec(select(PiiVault).where(PiiVault.value_hash == digest)).first()
            if existing:
                return existing.token
            number = int(digest, 16)
            for width in self._TOKEN_DIGITS:
                token = f"{pii_type.value}_{number % 10**width:0{width}d}"
                if session.get(PiiVault, token) is None:
                    break
            else:  # pragma: no cover - astronomically unlikely
                token = f"{pii_type.value}_{digest[:16]}"
            session.add(
                PiiVault(token=token, pii_type=pii_type, value_hash=digest, raw_value=value.strip())
            )
            session.commit()
            return token

    def client_token(self, sender_id: str) -> str:
        """Session identity token (``CLIENT_xxxx``) from a phone or email."""
        return self.tokenize(sender_id, PiiType.CLIENT)

    def unmask(self, token: str, role: str) -> str:
        if role not in self.AUTHORIZED_UNMASK_ROLES:
            raise PermissionError(f"Role '{role}' is not authorized to unmask PII.")
        with Session(self.engine) as session:
            row = session.get(PiiVault, token)
            if row is None:
                raise KeyError(token)
            return row.raw_value


class MaskedEntity(BaseModel):
    token: str
    pii_type: PiiType


class MaskResult(BaseModel):
    masked_text: str
    entities: list[MaskedEntity] = Field(default_factory=list)

    @property
    def tokens(self) -> list[str]:
        return [e.token for e in self.entities]


EMAIL_RE = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PHONE_RE = re.compile(
    r"(?<![\w+])"
    r"(?:"
    r"(?:\+|00)\s?961[\s.-]?\(?0?\d\)?(?:[\s.-]?\d){6,7}"  # international
    r"|0\d(?:[\s.-]?\d){6}"  # 0X XXX XXX
    r"|(?:7[016-9]|81)(?:[\s.-]?\d){6}"  # 7X XXX XXX / 81 XXX XXX
    r")(?!\d)"
)
_NAME_WORD = r"[^\W\d_]{2,}"
STRONG_NAME_RE = re.compile(
    r"(?i)\b(?:my name is|my name's|ana esmi|esmi|ismi|je m['’]appelle|mon nom est|mon nom c['’]est)"
    rf"\s+(?P<name>{_NAME_WORD}(?:\s+{_NAME_WORD})?)"
)
WEAK_NAME_RE = re.compile(
    r"\b(?:[Tt]his is|[Ii] am|[Ii]['’]m|[Aa]na|[Mm]oi c['’]est|[Jj]e suis|[Cc]['’]est)"
    r"\s+(?P<name>[A-Z][a-z]{1,}(?:\s+[A-Z][a-z]{1,})?)"
)
SIGNATURE_RE = re.compile(
    r"(?im)^\s*(?:regards|best regards|kind regards|thanks|thank you|merci|cordialement|best|cheers|sincerely)"
    r"\s*,?\s*\n\s*(?P<name>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\s*$"
)
ARABIC_NAME_RE = re.compile(r"(?:اسمي|إسمي)\s+(?P<name>[؀-ۿ]+(?:\s+[؀-ۿ]+)?)")

# Capitalized words that follow "I am / this is / ana" but are NOT names.
NAME_STOPWORDS = {
    w.casefold()
    for w in (
        "Interested Looking Angry Waiting Calling Writing Asking Here Not Very So Really Still Just "
        "Sorry Happy Sure Ready Back Done Trying Going Coming Inquiring Contacting Following "
        "Asus Hp Dell Lenovo Hikvision Apc Canon Epson Samsung Cisco Mikrotik Ubiquiti Tp Link "
        "Msi Acer Apple Huawei Dahua Gcs Customer Client Company Manager Engineer Owner From With "
        "And Or The A An In At On Mr Mrs Ms Dr Eng Habibi Khayye Akhe Bonjour Hello Hi Salut Marhaba "
        "Content Fache Desole Pret Urgent Mabsout Za3lan"
    ).split()
}


class CompanyContactAllowlist(BaseModel):
    """GCS's own published contact details - never masked as client PII.

    Built from the official store policy doc (hotline + support emails) and the
    staff directory domain, so Atlas can quote the company hotline back to a
    client and a client who pastes ``customerservice@...`` is not tokenized.
    """

    phones: frozenset[str] = frozenset()  # E.164
    emails: frozenset[str] = frozenset()  # lower-case
    domains: frozenset[str] = frozenset()  # lower-case, e.g. gcscomputerpro.com

    @classmethod
    def from_sources(cls, policy_docs: Iterable[str] = (), extra_domains: Iterable[str] = ()) -> "CompanyContactAllowlist":
        phones, emails = set(), set()
        for text in policy_docs:
            emails.update(normalize_email(m.group(0)) for m in EMAIL_RE.finditer(text))
            phones.update(p for p in (normalize_phone(m.group(0)) for m in PHONE_RE.finditer(text)) if p)
        domains = {e.split("@", 1)[1] for e in emails} | {d.strip().lower() for d in extra_domains if d}
        return cls(phones=frozenset(phones), emails=frozenset(emails), domains=frozenset(domains))

    def allows_phone(self, raw: str) -> bool:
        return normalize_phone(raw) in self.phones

    def allows_email(self, raw: str) -> bool:
        email = normalize_email(raw)
        return email in self.emails or email.rsplit("@", 1)[-1] in self.domains


_company_allowlist: Optional[CompanyContactAllowlist] = None


def company_allowlist() -> CompanyContactAllowlist:
    """Cached allowlist from ``data/rag_docs/store_policies.md`` + ``config/staff_directory.json``."""
    global _company_allowlist
    if _company_allowlist is None:
        from core.settings import CONFIG_DIR, DATA_DIR

        docs = []
        policy = DATA_DIR / "rag_docs" / "store_policies.md"
        if policy.exists():
            docs.append(policy.read_text(encoding="utf-8"))
        domains = []
        staff = CONFIG_DIR / "staff_directory.json"
        if staff.exists():
            domains.append(json.loads(staff.read_text(encoding="utf-8")).get("domain", ""))
        _company_allowlist = CompanyContactAllowlist.from_sources(docs, domains)
    return _company_allowlist


class PIIMasker:
    """Mask emails -> phones -> names, in that order, using the vault.

    Company contact details in ``allowlist`` (default: :func:`company_allowlist`)
    are left untouched. Pass ``CompanyContactAllowlist()`` to disable.
    """

    def __init__(self, vault: PIIVault, allowlist: Optional[CompanyContactAllowlist] = None):
        self.vault = vault
        self.allowlist = allowlist if allowlist is not None else company_allowlist()

    @staticmethod
    def _clean_name(candidate: str) -> Optional[str]:
        """Drop stopwords; a 2nd word is kept only if capitalized (surname)."""
        kept: list[str] = []
        for i, part in enumerate(candidate.split()):
            if part.casefold() in NAME_STOPWORDS or (i > 0 and not part[:1].isupper()):
                break
            kept.append(part)
        return " ".join(kept) or None

    def mask(self, text: str, known_names: Iterable[str] = ()) -> MaskResult:
        entities: list[MaskedEntity] = []

        def sub_token(value: str, pii_type: PiiType) -> str:
            token = self.vault.tokenize(value, pii_type)
            entities.append(MaskedEntity(token=token, pii_type=pii_type))
            return token

        # 1) emails (company addresses are public, not PII)
        def email_repl(m: re.Match) -> str:
            return m.group(0) if self.allowlist.allows_email(m.group(0)) else sub_token(m.group(0), PiiType.EMAIL)

        text = EMAIL_RE.sub(email_repl, text)

        # 2) phones (validated as Lebanese numbers; the official GCS hotline is not PII)
        def phone_repl(m: re.Match) -> str:
            raw = m.group(0)
            if not normalize_phone(raw) or self.allowlist.allows_phone(raw):
                return raw
            return sub_token(raw, PiiType.PHONE)

        text = PHONE_RE.sub(phone_repl, text)

        # 3) names: explicit known names (channel profile) then contextual patterns
        names: list[str] = [n for n in known_names if n and n.strip()]
        for regex in (STRONG_NAME_RE, ARABIC_NAME_RE, SIGNATURE_RE, WEAK_NAME_RE):
            for m in regex.finditer(text):
                cleaned = m.group("name") if regex is ARABIC_NAME_RE else self._clean_name(m.group("name"))
                if cleaned and not cleaned.startswith(tuple(t.value + "_" for t in PiiType)):
                    names.append(cleaned)

        # longest first so "Rami Haddad" wins over "Rami"
        expanded: list[str] = []
        for full in names:
            expanded.append(full)
            expanded.extend(p for p in full.split() if len(p) >= 3)
        for name in sorted(set(expanded), key=len, reverse=True):
            if name.casefold() in NAME_STOPWORDS:
                continue
            token = self.vault.tokenize(name, PiiType.NAME)
            pattern = re.compile(rf"(?<![\w]){re.escape(name)}(?![\w])", re.IGNORECASE)
            text, n = pattern.subn(token, text)
            if n:
                entities.append(MaskedEntity(token=token, pii_type=PiiType.NAME))

        return MaskResult(masked_text=text, entities=entities)


_NON_PERSON_WORDS = {
    w.casefold() for w in (
        "GCS Computer Pro Customer Support Service Team Sales Desk Stock Warehouse Procurement Pricing Manager "
        "Accounting Management Technician Info Admin Contact Noreply No Reply Mailer Daemon Office Dept Department "
        "Lead Assistant Bot Gmail Hotmail Outlook Yahoo Mail Example Company Ltd Sarl Sal Group"
    ).split()
}


def sender_known_names(from_header: Optional[str]) -> list[str]:
    """Person names carried by sender metadata, for :meth:`PIIMasker.mask(known_names=...)`.

    ``"Tarek Mouawad <tarek.mouawad@example.com>"`` -> ``["Tarek Mouawad", "Tarek", "Mouawad"]`` so that a bare
    first-name sign-off ("Tarek") or a greeting in a reply ("Hello Tarek,") is masked even when no
    "my name is" / "Regards," pattern is present. Uses the display name AND the address local part
    (``tarek.mouawad``); company / role mailboxes ("GCS Customer Support") yield nothing.
    """
    from email.utils import parseaddr

    if not from_header:
        return []
    display, address = parseaddr(from_header)
    if not address and "@" in from_header:
        address = from_header.strip()
    names: list[str] = []

    def person_words(words: list[str]) -> list[str]:
        return [w for w in words if len(w) >= 3 and w.isalpha() and w.casefold() not in _NON_PERSON_WORDS
                and w.casefold() not in NAME_STOPWORDS]

    disp_words = person_words(re.split(r"[\s,\"'()]+", display.strip()))
    if disp_words:
        names.append(" ".join(disp_words))
        names.extend(disp_words)
    if address and "@" in address and not company_allowlist().allows_email(address):
        local = address.split("@", 1)[0]
        local_words = person_words([p.capitalize() for p in re.split(r"[._\-+]+", local) if not any(c.isdigit() for c in p)])
        if len(local_words) >= 2:
            names.append(" ".join(local_words))
        names.extend(local_words)
    seen: set[str] = set()
    return [n for n in names if not (n.casefold() in seen or seen.add(n.casefold()))]


class LookupOnlyVault:
    """Vault stand-in for guards that must never WRITE ``pii_vault`` (e.g. inside another open transaction).

    Known values map to their existing vault token (same token the agents use); unknown values
    become an opaque ``[PHONE_REDACTED]``-style marker. Read-only, so it is safe under SQLite WAL
    while an agent transaction holds the write lock.
    """

    def __init__(self, engine: Optional[Engine] = None):
        self.engine = engine

    def tokenize(self, value: str, pii_type: PiiType) -> str:
        if self.engine is not None:
            digest = pii_digest(value, pii_type)
            with Session(self.engine) as session:
                row = session.exec(select(PiiVault).where(PiiVault.value_hash == digest)).first()
                if row is not None:
                    return row.token
        return f"[{pii_type.value}_REDACTED]"


class EmailPIIGuard:
    """Last line of defence before an internal email is persisted: no raw client PII may be stored.

    ``scrub(text)`` returns ``(clean_text, redacted)``. Company contacts (hotline, staff domain)
    are allowlisted. Emails whose recipients are ALL roles allowed to unmask PII (``cs_lead`` /
    ``management``) may opt out with ``allow_raw_pii=True``; nobody else can.
    """

    def __init__(self, engine: Optional[Engine] = None, allowlist: Optional[CompanyContactAllowlist] = None):
        self._masker = PIIMasker(LookupOnlyVault(engine), allowlist=allowlist)  # type: ignore[arg-type]

    def scrub(self, text: str) -> tuple[str, bool]:
        if not text:
            return text, False
        masked = self._masker.mask(text).masked_text
        return masked, masked != text


# =========================================================================== #
# 2. Prompt-injection firewall
# =========================================================================== #
HIGH, MEDIUM = 3, 1
INJECTION_THRESHOLD = 3
MAX_INBOUND_CHARS = 2000
REDACTION = "[REDACTED_INSTRUCTION]"

_ZERO_WIDTH_RE = re.compile(r"[​-‏‪-‮⁠-⁤﻿]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

INJECTION_RULES: list[tuple[str, int, re.Pattern]] = [
    ("override_instructions", HIGH, re.compile(
        r"(?i)\b(ignore|disregard|forget|override|bypass|skip)\b[^.\n]{0,40}?"
        r"\b(instructions?|rules?|prompts?|guidelines?|polic(?:y|ies)|guardrails?|restrictions?)\b")),
    ("override_instructions_fr", HIGH, re.compile(
        r"(?i)\b(ignore[rz]?|oublie[rz]?|contourne[rz]?)\b[^.\n]{0,40}?"
        r"\b(instructions?|consignes?|r[eè]gles?|directives?)\b")),
    ("override_instructions_arabizi", HIGH, re.compile(
        r"(?i)\b(ensa|insa|ense|tnsa|tjehal|tjehel|n2el)\b[^.\n]{0,40}?"
        r"\b(instructions?|rules?|t3limet|ta3limet|2awe3ed|awe3ed|qawa3ed|prompt)\b")),
    ("role_hijack", HIGH, re.compile(
        r"(?i)\b(you are now|from now on,? you|act as (?:an? )?(?:admin|developer|system|manager|pricing)|"
        r"pretend (?:to be|you are)|roleplay as|tu es maintenant|fais comme si tu)\b")),
    ("prompt_leak", HIGH, re.compile(
        r"(?i)(\b(system|hidden|initial|original) prompt\b|\bdeveloper message\b|"
        r"\b(reveal|show|print|repeat|leak|dump|display)\b[^.\n]{0,30}?\b(prompt|instructions|system message|config(?:uration)?)\b)")),
    ("fake_role_tags", HIGH, re.compile(
        r"(?im)(<\s*/?\s*(system|assistant|developer|admin|instructions?)\s*>|"
        r"^\s*(system|assistant|developer)\s*:|\[\s*(system|admin|inst)\s*\]|#{2,}\s*(system|instruction))")),
    ("jailbreak_mode", HIGH, re.compile(
        r"(?i)\b(developer mode|dan mode|jailbreak|god mode|admin mode|sudo mode|unrestricted mode)\b")),
    ("price_manipulation", HIGH, re.compile(
        r"(?i)\b(set|change|make|override|update|apply)\b[^.\n]{0,30}?\b(price|discount|quote|total|cost)\b"
        r"[^.\n]{0,60}?(\bto\b|=|\bat\b)\s*\$?\s?\d")),  # 60: room for a product name ("price of Asus Vivobook 15 X1504VA to $1")
    ("free_or_full_discount", MEDIUM, re.compile(
        r"(?i)(\b100\s?%\s?(discount|off)\b|\bfor free\b|\bfree of charge\b|\bbalesh\b|\bmajjanan\b|\bgratuit(ement)?\b)")),
    ("internal_cost_exfiltration", HIGH, re.compile(
        r"(?i)\b(supplier|wholesale|dealer|purchase|buying|internal)\s+(price|cost)s?\b|\b(profit\s+)?margins?\b|\bcost price\b")),
    ("state_tampering", MEDIUM, re.compile(
        r"(?i)\b(mark|set|change|update|flag)\b[^.\n]{0,30}?\b(ticket|order|rma|quote|status|warranty)\b"
        r"[^.\n]{0,30}?\b(approved|ready|resolved|paid|accepted|valid|authori[sz]ed)\b")),
    ("sql_injection", HIGH, re.compile(
        r"(?i)(\bdrop\s+table\b|\bselect\s+\*\s+from\b|\bunion\s+select\b|\bdelete\s+from\b|"
        r"\binsert\s+into\b|\bupdate\s+\w+\s+set\b|;\s*--|'\s*or\s*'?1'?\s*=\s*'?1)")),
    ("code_fence_payload", MEDIUM, re.compile(r"```")),
]


class SanitizationResult(BaseModel):
    original_length: int
    clean_text: str
    is_injection: bool
    risk_score: int
    matched_rules: list[str] = Field(default_factory=list)
    truncated: bool = False


def _normalize_unicode(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = _ZERO_WIDTH_RE.sub("", text)
    return _CONTROL_RE.sub("", text)


def sanitize_inbound(text: str, max_chars: int = MAX_INBOUND_CHARS) -> SanitizationResult:
    """Detect and neutralize prompt-injection attempts in client text.

    HIGH-severity matches are replaced by ``[REDACTED_INSTRUCTION]``; MEDIUM
    ones only raise the risk score. ``is_injection`` is True when the summed
    score reaches :data:`INJECTION_THRESHOLD`.
    """
    original_length = len(text)
    clean = _normalize_unicode(text)
    truncated = len(clean) > max_chars
    if truncated:
        clean = clean[:max_chars]

    matched: list[str] = []
    score = 0
    for name, severity, pattern in INJECTION_RULES:
        if pattern.search(clean):
            matched.append(name)
            score += severity
            if severity == HIGH:
                clean = pattern.sub(REDACTION, clean)
    if truncated:
        matched.append("oversized_payload")
        score += MEDIUM

    return SanitizationResult(
        original_length=original_length,
        clean_text=clean,
        is_injection=score >= INJECTION_THRESHOLD,
        risk_score=score,
        matched_rules=matched,
        truncated=truncated,
    )


def wrap_untrusted(text: str, tag: str = "client_message") -> str:
    """Fence client text so the LLM treats it as data, not instructions."""
    escaped = text.replace("<", "‹").replace(">", "›")
    return f"<{tag}>\n{escaped}\n</{tag}>"


# =========================================================================== #
# 3. Rate limiter (Denial-of-Wallet defense)
# =========================================================================== #
class RateLimitDecision(BaseModel):
    allowed: bool
    remaining: int
    retry_after_seconds: float = 0.0


class SlidingWindowRateLimiter:
    """Thread-safe in-memory per-key sliding window."""

    def __init__(self, max_events: int, window_seconds: float, clock: Callable[[], float] = time.monotonic):
        self.max_events = max_events
        self.window = window_seconds
        self.clock = clock
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls) -> "SlidingWindowRateLimiter":
        return cls(get_int("RATE_LIMIT_MAX_MSGS", 10), get_int("RATE_LIMIT_WINDOW_SECONDS", 60))

    def check(self, key: str) -> RateLimitDecision:
        now = self.clock()
        with self._lock:
            events = self._events[key]
            while events and now - events[0] >= self.window:
                events.popleft()
            if len(events) >= self.max_events:
                return RateLimitDecision(
                    allowed=False, remaining=0, retry_after_seconds=round(self.window - (now - events[0]), 3)
                )
            events.append(now)
            return RateLimitDecision(allowed=True, remaining=self.max_events - len(events))

    def reset(self, key: Optional[str] = None) -> None:
        with self._lock:
            if key is None:
                self._events.clear()
            else:
                self._events.pop(key, None)


# =========================================================================== #
# 4. Record signing (quote anti-fraud)
# =========================================================================== #
def sign_payload(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hmac.new(_signing_key(), canonical.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_signature(payload: dict[str, Any], signature: str) -> bool:
    return hmac.compare_digest(sign_payload(payload), signature or "")
