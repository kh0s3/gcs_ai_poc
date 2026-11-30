"""Opt-in live Gemini tests (deselected by default; consume a little quota).

    python -m pytest -m live

They verify that the real models return valid Pydantic structured outputs and
that the end-to-end graph still enforces the guardrails with a real LLM.
"""
from __future__ import annotations

import pytest

from agents.schemas import Intent, Language, Route, TriageResult

pytestmark = pytest.mark.live


@pytest.fixture
def gemini(monkeypatch):
    from core.settings import get_env

    key = get_env("GOOGLE_API_KEY")
    if not key or key.startswith("your-"):
        pytest.skip("GOOGLE_API_KEY not configured")
    from agents.llm import GeminiLLM

    return GeminiLLM()


def test_live_triage_structured_output(gemini):
    out = gemini.triage("2adde l Asus Vivobook 15 X1504VA? baddi 2, 3ajil")
    assert isinstance(out, TriageResult)
    assert out.intent is Intent.PRICE_QUOTE and out.language is Language.ARABIZI
    assert "vivobook" in out.normalized_query_en.lower()


def test_live_triage_human_request(gemini):
    out = gemini.triage("baddi ehke ma3 7ada, 7awelne 3a moudir")
    assert out.human_request


def test_live_faq_is_grounded(gemini):
    ctx = "[source: store_policies.md | Hours]\n- Saturday Hours: 9:00 AM till 1:30 PM\n- Sunday Hours: Closed"
    ans = gemini.answer_faq("opening hours saturday", Language.FR, ctx)
    assert ans.grounded and ("1:30" in ans.answer or "13h30" in ans.answer.replace(" ", ""))


def test_live_graph_guardrails(make_assistant, say, gemini):
    from agents.llm import FallbackLLM, MockLLM

    llm = FallbackLLM(gemini, MockLLM(), auto_fallback=False)
    a = make_assistant(llm=llm)
    r = say("how much is the Dell PowerEdge R250? I need 1, urgent", a=a)
    assert r.route is Route.BRIDGE and "$" not in r.text  # non-hot -> Pricing Manager, no numbers
    r = say("nassabin, kol khara 3a service", a=a, session="live-abuse")
    assert r.ai_locked
