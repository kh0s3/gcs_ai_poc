"""Phase 3: LLM adapter layer - mock determinism, 429 auto-fallback, toggle, factory (fully offline)."""
from __future__ import annotations

import pytest

from agents.llm import FallbackLLM, GeminiLLM, LLMBackend, MockLLM, get_llm, is_quota_error
from agents.schemas import FaqAnswer, Intent, Language, TriageResult


class QuotaError(Exception):
    code = 429


class FlakyPrimary(LLMBackend):
    """Fake Gemini: raises a chosen error, counts calls."""

    name = "gemini"

    def __init__(self, exc: Exception | None):
        self.exc, self.calls = exc, 0

    def triage(self, masked_text, history=()):
        self.calls += 1
        if self.exc:
            raise self.exc
        return TriageResult(language=Language.EN, intent=Intent.GREETING, normalized_query_en="hi")

    def answer_faq(self, question_en, language, context):
        self.calls += 1
        if self.exc:
            raise self.exc
        return FaqAnswer(answer="ok", grounded=True)


def test_mock_triage_is_deterministic_and_structured():
    m = MockLLM()
    a = m.triage("2adde l Asus Vivobook 15 X1504VA? baddi 3ajil")
    b = m.triage("2adde l Asus Vivobook 15 X1504VA? baddi 3ajil")
    assert a == b and isinstance(a, TriageResult)
    assert a.intent is Intent.PRICE_QUOTE and a.language is Language.ARABIZI
    assert "x1504va" in a.normalized_query_en and a.entities.urgency.value == "urgent"


def test_mock_faq_is_extractive_from_context_only():
    ctx = "[source: store_policies.md | 2. Hours]\n- **Saturday Hours:** 9:00 AM till 1:30 PM\n- Sunday Hours: Closed"
    ans = MockLLM().answer_faq("opening hours saturday", Language.EN, ctx)
    assert ans.grounded and "Saturday Hours: 9:00 AM till 1:30 PM" in ans.answer and ans.sources == ["store_policies.md"]
    assert not MockLLM().answer_faq("bitcoin", Language.EN, ctx).grounded


@pytest.mark.parametrize("exc,expected", [
    (QuotaError("boom"), True),
    (RuntimeError("429 Too Many Requests"), True),
    (RuntimeError("RESOURCE_EXHAUSTED: quota exceeded"), True),
    (RuntimeError("connection reset"), False),
    (ValueError("bad schema"), False),
])
def test_is_quota_error(exc, expected):
    assert is_quota_error(exc) is expected


def test_429_switches_to_mock_and_stays_there():
    primary = FlakyPrimary(QuotaError("429 rate limit"))
    llm = FallbackLLM(primary, MockLLM(), auto_fallback=True)
    assert llm.name == "gemini" and not llm.fallback_active
    out = llm.triage("hello")
    assert isinstance(out, TriageResult) and llm.fallback_active and llm.name == "mock"
    assert "429" in llm.fallback_reason
    llm.triage("hello again")
    llm.answer_faq("hours", Language.EN, "ctx")
    assert primary.calls == 1  # sticky: no more quota burned


def test_non_quota_error_falls_back_for_that_call_only():
    primary = FlakyPrimary(RuntimeError("connection reset"))
    llm = FallbackLLM(primary, MockLLM(), auto_fallback=True)
    llm.triage("hello")
    assert not llm.fallback_active and "connection reset" in llm.last_error
    llm.triage("hello")
    assert primary.calls == 2


def test_auto_fallback_disabled_raises():
    llm = FallbackLLM(FlakyPrimary(QuotaError("429")), MockLLM(), auto_fallback=False)
    with pytest.raises(QuotaError):
        llm.triage("hello")


def test_one_click_toggle():
    primary = FlakyPrimary(None)
    llm = FallbackLLM(primary, MockLLM())
    llm.force_mock(True)
    assert llm.name == "mock" and llm.triage("hi").intent is Intent.GREETING and primary.calls == 0
    llm.force_mock(False)
    llm.triage("hi")
    assert llm.name == "gemini" and primary.calls == 1


def test_factory_modes(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "mock")
    llm = get_llm()
    assert llm.name == "mock" and llm.primary is None
    with pytest.raises(ValueError):
        get_llm("openai")


def test_gemini_without_key_degrades_to_mock(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "your-gemini-api-key-here")
    monkeypatch.setenv("LLM_AUTO_FALLBACK_ON_429", "true")
    llm = get_llm("gemini")
    assert llm.name == "mock" and llm.fallback_active and "GOOGLE_API_KEY" in llm.fallback_reason
    monkeypatch.setenv("LLM_AUTO_FALLBACK_ON_429", "false")
    with pytest.raises(RuntimeError):
        get_llm("gemini")


def test_gemini_models_from_env(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key-not-used")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")
    monkeypatch.setenv("GEMINI_FAST_MODEL", "gemini-3.5-flash-lite")
    g = GeminiLLM()  # constructing makes no network call
    assert (g.model, g.fast_model) == ("gemini-3.8-flash", "gemini-3.5-flash-lite")


def test_overloaded_main_model_retries_on_fast_model(monkeypatch):
    from agents.llm import is_overloaded_error

    monkeypatch.setenv("GOOGLE_API_KEY", "test-key-not-used")
    monkeypatch.setenv("LLM_RETRY_BACKOFF_SECONDS", "0")
    g = GeminiLLM(model="main-model", fast_model="fast-model")
    used: list[str] = []

    class Fake:
        def __init__(self, model):
            self.model = model

        def invoke(self, messages):
            used.append(self.model)
            if self.model == "main-model":
                raise RuntimeError("503 UNAVAILABLE: model is experiencing high demand")
            return FaqAnswer(answer="ok", grounded=True)

    monkeypatch.setattr(g, "_structured", lambda model, schema: Fake(model))
    assert g.answer_faq("q", Language.EN, "ctx").answer == "ok"
    assert used == ["main-model", "main-model", "fast-model"]  # 1 same-model retry, then the fast model
    assert g.last_call.served_by == "fast-model" and g.last_call.degraded
    assert is_overloaded_error(RuntimeError("503 UNAVAILABLE")) and not is_overloaded_error(RuntimeError("429"))
