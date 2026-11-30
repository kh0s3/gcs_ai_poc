"""Part A (pre-Phase 4): Gemini transport resilience, model ladder and honest provenance (fully offline).

Reproduces the live failure ``RemoteProtocolError: Server disconnected without sending a response``
seen on ``python -m agents.live_smoke`` and proves that a dropped socket never crashes an agent turn.
"""
from __future__ import annotations

import http.client

import httpx
import pytest

from agents.llm import (
    FallbackLLM,
    GeminiLLM,
    MockLLM,
    error_kind,
    is_quota_error,
    is_timeout_error,
    is_transient_error,
    is_transport_error,
)
from agents.schemas import FaqAnswer, Intent, Language, TriageResult

DROP = "Server disconnected without sending a response."


def remote_protocol_error() -> httpx.RemoteProtocolError:
    return httpx.RemoteProtocolError(DROP)


class SdkError(Exception):
    """Stand-in for google.genai.errors.ServerError / ClientError (carries an HTTP code)."""

    def __init__(self, code: int, msg: str):
        super().__init__(f"{code} {msg}")
        self.code = code


class FakeChatFactory:
    """Replaces ``langchain_google_genai.ChatGoogleGenerativeAI``.

    ``plan[model]`` is a queue of outcomes per invoke: an exception instance to raise, or "ok".
    Every *construction* is counted so the tests can prove a dropped socket gets a brand-new client.
    """

    def __init__(self, plan: dict[str, list]):
        self.plan = plan
        self.builds: list[str] = []
        self.invokes: list[str] = []

    def __call__(self, *, model, **kwargs):
        factory = self
        factory.builds.append(model)

        class Chat:
            def with_structured_output(self, schema):
                class Runnable:
                    def invoke(self, messages):
                        factory.invokes.append(model)
                        queue = factory.plan.get(model) or ["ok"]
                        outcome = queue.pop(0) if len(queue) > 1 else queue[0]
                        if isinstance(outcome, BaseException):
                            raise outcome
                        if schema is TriageResult:
                            return TriageResult(language=Language.EN, intent=Intent.GREETING,
                                                normalized_query_en=f"hi from {model}")
                        return FaqAnswer(answer=f"answer from {model}", grounded=True)

                return Runnable()

        return Chat()


@pytest.fixture
def gemini(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key-not-used")
    monkeypatch.setenv("LLM_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setenv("LLM_TRANSIENT_RETRIES", "1")

    def make(plan: dict[str, list]):
        import langchain_google_genai

        fake = FakeChatFactory(plan)
        monkeypatch.setattr(langchain_google_genai, "ChatGoogleGenerativeAI", fake)
        return GeminiLLM(model="main-model", fast_model="fast-model"), fake

    return make


# ---------------------------------------------------------------- classification
@pytest.mark.parametrize("exc", [
    remote_protocol_error(),
    httpx.ConnectError("connection refused"),
    httpx.ReadTimeout("read timed out"),
    http.client.RemoteDisconnected("Remote end closed connection without response"),
    ConnectionResetError(10054, "An existing connection was forcibly closed by the remote host"),
])
def test_transport_errors_are_transient_not_quota(exc):
    assert is_transport_error(exc) and is_transient_error(exc) and not is_quota_error(exc)


def test_wrapped_transport_error_is_found_in_the_cause_chain():
    try:
        try:
            raise remote_protocol_error()
        except httpx.RemoteProtocolError as inner:
            raise RuntimeError("langchain wrapper: generation failed") from inner
    except RuntimeError as outer:
        assert is_transport_error(outer) and error_kind(outer) == "RemoteProtocolError"


@pytest.mark.parametrize("code,transient", [(500, True), (502, True), (503, True), (504, True),
                                            (400, False), (404, False)])
def test_http_status_classification(code, transient):
    exc = SdkError(code, "UNAVAILABLE" if transient else "INVALID_ARGUMENT")
    assert is_transient_error(exc) is transient
    assert error_kind(exc) == (f"HTTP {code}" if transient else "SdkError")


def test_quota_is_never_transient():
    exc = SdkError(429, "RESOURCE_EXHAUSTED")
    assert is_quota_error(exc) and not is_transient_error(exc) and error_kind(exc) == "429/QUOTA"


def test_timeouts_are_detected():
    assert is_timeout_error(httpx.ReadTimeout("x")) and not is_timeout_error(remote_protocol_error())


# ---------------------------------------------------------------- GeminiLLM ladder
def test_remote_protocol_error_retries_same_model_with_a_fresh_client(gemini):
    g, fake = gemini({"fast-model": [remote_protocol_error(), "ok"]})
    out = g.triage("bonjour, ayya se3a btefta7o l sabet?")
    assert out.normalized_query_en == "hi from fast-model"
    assert fake.invokes == ["fast-model", "fast-model"]
    assert fake.builds == ["fast-model", "fast-model"]  # dead pooled socket -> brand-new client
    call = g.last_call
    assert call.served_by == "fast-model" and not call.degraded
    assert call.attempts == ["fast-model: RemoteProtocolError"]


def test_persistent_drop_on_fast_model_falls_back_to_main_model_for_triage(gemini):
    g, fake = gemini({"fast-model": [remote_protocol_error()]})
    out = g.triage("hello")
    assert out.normalized_query_en == "hi from main-model"
    assert fake.invokes == ["fast-model", "fast-model", "main-model"]
    assert g.last_call.degraded and "fallback from fast-model" in g.last_call.label()


def test_invalid_primary_model_falls_back_to_fast_model_without_retry(gemini):
    g, fake = gemini({"main-model": [SdkError(404, "models/main-model is not found")]})
    ans = g.answer_faq("hours", Language.EN, "ctx")
    assert ans.answer == "answer from fast-model"
    assert fake.invokes == ["main-model", "fast-model"]  # non-transient: no same-model retry
    assert g.last_call.attempts == ["main-model: SdkError"]


@pytest.mark.parametrize("exc", [httpx.ReadTimeout("timed out"), SdkError(504, "DEADLINE_EXCEEDED")])
def test_timeout_or_504_skips_same_model_retry(gemini, exc):
    g, fake = gemini({"main-model": [exc]})
    assert g.answer_faq("hours", Language.EN, "ctx").answer == "answer from fast-model"
    assert fake.invokes == ["main-model", "fast-model"]


def test_quota_is_not_retried_and_is_raised(gemini):
    g, fake = gemini({"fast-model": [SdkError(429, "RESOURCE_EXHAUSTED quota")]})
    with pytest.raises(SdkError):
        g.triage("hi")
    assert fake.invokes == ["fast-model"] and g.last_call.served_by == "none"


def test_ladder_exhausted_raises_with_attempt_notes(gemini):
    g, fake = gemini({"fast-model": [remote_protocol_error()], "main-model": [SdkError(503, "high demand")]})
    with pytest.raises(Exception) as info:
        g.triage("hi")
    assert len(fake.invokes) == 4
    assert any("ladder exhausted" in n for n in getattr(info.value, "__notes__", []))


# ---------------------------------------------------------------- FallbackLLM / agent turns
def test_dropped_socket_never_crashes_a_call_mock_answers_and_provenance_is_honest(gemini):
    g, _ = gemini({"fast-model": [remote_protocol_error()], "main-model": [remote_protocol_error()]})
    llm = FallbackLLM(g, MockLLM(), auto_fallback=True)
    llm.begin_turn()
    out = llm.triage("bonjour, ayya se3a btefta7o l sabet?")
    assert isinstance(out, TriageResult) and out.intent is Intent.FAQ  # mock rules
    assert not llm.fallback_active  # transport problems are per-call, not sticky like 429
    (call,) = llm.turn_trace()
    assert call.served_by == "mock" and call.requested == "fast-model" and call.degraded
    assert "RemoteProtocolError" in call.label() and "RemoteProtocolError" in llm.last_error


def test_agent_turn_survives_remote_protocol_error_end_to_end(gemini, make_assistant, say):
    g, _ = gemini({"fast-model": [remote_protocol_error()], "main-model": [remote_protocol_error()]})
    a = make_assistant(llm=FallbackLLM(g, MockLLM(), auto_fallback=True))
    reply = say("bonjour, ayya se3a btefta7o l sabet?", a=a)
    assert reply.text and "1:30" in reply.text  # grounded FAQ still answered (mock, extractive)
    assert reply.llm_degraded and reply.llm_backend == "gemini" and not reply.llm_fallback_active
    assert any(c.startswith("triage=mock (fallback from fast-model") for c in reply.llm_calls)


def test_healthy_turn_reports_live_models(gemini, make_assistant, say):
    g, _ = gemini({})
    a = make_assistant(llm=FallbackLLM(g, MockLLM(), auto_fallback=True))
    reply = say("hello", a=a)
    assert reply.llm_calls == ["triage=fast-model"] and not reply.llm_degraded


def test_mock_mode_turn_is_not_degraded(say):
    reply = say("bonjour, ayya se3a btefta7o l sabet?")
    assert reply.llm_backend == "mock" and not reply.llm_degraded
    assert reply.llm_calls and all(c.endswith("=mock") for c in reply.llm_calls)


def test_gemini_api_key_alias(monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "alias-key")
    assert GeminiLLM().api_key == "alias-key"


# ---------------------------------------------------------------- circuit breaker (Phase 5 Part A)
class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def breaker_gemini(monkeypatch):
    from agents.llm import CircuitBreaker

    monkeypatch.setenv("GOOGLE_API_KEY", "test-key-not-used")
    monkeypatch.setenv("LLM_RETRY_BACKOFF_SECONDS", "0")
    clock = FakeClock()
    breaker = CircuitBreaker(threshold=2, cooldown_seconds=180, clock=clock)

    def make(plan):
        import langchain_google_genai

        fake = FakeChatFactory(plan)
        monkeypatch.setattr(langchain_google_genai, "ChatGoogleGenerativeAI", fake)
        return GeminiLLM(model="main-model", fast_model="fast-model", breaker=breaker), fake

    return make, breaker, clock


def test_circuit_opens_after_consecutive_504s_and_skips_the_stalling_model(breaker_gemini):
    make, breaker, clock = breaker_gemini
    g, fake = make({"main-model": [SdkError(504, "DEADLINE_EXCEEDED")]})
    for _ in range(2):  # two stalled FAQ turns
        assert g.answer_faq("hours", Language.EN, "ctx").answer == "answer from fast-model"
    assert fake.invokes.count("main-model") == 2 and not breaker.available("main-model")
    fake.invokes.clear()
    ans = g.answer_faq("hours", Language.EN, "ctx")  # third turn: no stall at all
    assert ans.answer == "answer from fast-model" and fake.invokes == ["fast-model"]
    assert g.last_call.degraded and "DEMOTED (circuit open 180s)" in g.last_call.label()
    assert breaker.status() == {"main-model": 180.0}


def test_circuit_half_opens_after_cooldown_and_closes_on_success(breaker_gemini):
    make, breaker, clock = breaker_gemini
    g, fake = make({"main-model": [SdkError(503, "high demand"), SdkError(503, "high demand"), "ok"]})
    g.transient_retries = 0
    g.answer_faq("q", Language.EN, "ctx")
    g.answer_faq("q", Language.EN, "ctx")
    assert not breaker.available("main-model")
    clock.t += 181
    assert breaker.available("main-model")
    assert g.answer_faq("q", Language.EN, "ctx").answer == "answer from main-model"
    assert breaker.status() == {} and not g.last_call.degraded


def test_single_failure_does_not_demote_and_success_resets_count(breaker_gemini):
    make, breaker, clock = breaker_gemini
    g, fake = make({"main-model": [httpx.ReadTimeout("slow"), "ok", httpx.ReadTimeout("slow")]})
    g.answer_faq("q", Language.EN, "ctx")
    g.answer_faq("q", Language.EN, "ctx")  # success resets the streak
    g.answer_faq("q", Language.EN, "ctx")
    assert breaker.available("main-model")


def test_missing_model_is_demoted(breaker_gemini):
    make, breaker, clock = breaker_gemini

    class ModelNotFound(Exception):
        pass

    g, fake = make({"main-model": [ModelNotFound("GoogleModelNotFoundError: models/main-model")]})
    g.answer_faq("q", Language.EN, "ctx")
    g.answer_faq("q", Language.EN, "ctx")
    assert not breaker.available("main-model")


def test_quota_does_not_trip_the_breaker(breaker_gemini):
    make, breaker, clock = breaker_gemini
    g, _ = make({"fast-model": [SdkError(429, "RESOURCE_EXHAUSTED")]})
    for _ in range(3):
        with pytest.raises(SdkError):
            g.triage("hi")
    assert breaker.available("fast-model")  # 429 is handled by the sticky mock fallback instead


def test_all_models_demoted_still_tries_them(breaker_gemini):
    make, breaker, clock = breaker_gemini
    g, fake = make({})
    for m in ("main-model", "fast-model"):
        breaker.failure(m)
        breaker.failure(m)
    assert g.triage("hi").normalized_query_en == "hi from fast-model"


# ---------------------------------------------------------------- FAQ numerals rule
def test_faq_prompt_demands_exact_numerals():
    from agents.llm import FAQ_SYSTEM

    text = FAQ_SYSTEM.format(language="arabizi")
    assert "EXACTLY" in text and "1:30 PM" in text and "se3a" in text and "never \"sefe\"" in text


def test_spelled_out_hours_fall_back_to_extractive_digits(make_assistant, say):
    from agents.llm import FallbackLLM, LLMBackend

    class Wordy(LLMBackend):
        name = "gemini"

        def __init__(self):
            self.mock = MockLLM()

        def triage(self, masked_text, history=()):
            return self.mock.triage(masked_text, history)

        def answer_faq(self, question_en, language, context):
            return FaqAnswer(answer="Nhar el sabt mnefta7 min sefet tesa la sefe w noss.", grounded=True)

    a = make_assistant(llm=FallbackLLM(Wordy(), MockLLM()))
    r = say("bonjour, ayya se3a btefta7o l sabet?", a=a)
    assert "1:30" in r.text and "sefe" not in r.text, (r.triage or {}).get("faq_topic")
